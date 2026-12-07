"""M1 安全与数据一致性止血回归测试。"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap

import pytest

from app import mfa, sysconf
from tests.test_roles import ROOT, call
from tests.test_v11_org import _school
from tests.test_v11_scoring import env  # noqa: F401


def test_keyed_hash_works_on_modern_cryptography():
    h1 = sysconf.keyed_hash("id_no", "110101200801011234")
    h2 = sysconf.keyed_hash("id_no", "110101200801011234")
    h3 = sysconf.keyed_hash("mfa_recovery", "110101200801011234")
    assert len(h1) == 64 and h1 == h2 and h1 != h3


def test_demo_principal_cannot_operate_backup_and_ssrf_blocked(env):  # noqa: F811
    base, data = env
    S = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    P_real = _school(base, S, "正式高中", ["senior"], "63")
    P_demo = _school(base, S, "【演示】体验中学", ["junior"], "63")
    bdir = tempfile.mkdtemp(prefix="hb_m1_bk_")
    assert call(base, "PUT", "/api/platform/backup/settings", {"target": "local", "local_path": bdir, "backup_password": "StrongPassword!123"}, S)[0] == 200
    # 演示学校校长无权操作平台备份，正式学校在存在演示校（多校）时也无权操作
    assert call(base, "POST", "/api/backup/run", {}, P_demo)[0] == 403
    assert call(base, "GET", "/api/backup/snapshots", None, P_demo)[0] == 403
    assert call(base, "POST", "/api/backup/run", {}, P_real)[0] == 403
    # 平台管理员可正常执行，且非法 stamp 被拒绝
    assert call(base, "POST", "/api/backup/run", {}, S)[0] == 200
    assert call(base, "POST", "/api/backup/restore", {"stamp": "../evil", "confirm": "确认恢复"}, S)[0] == 400
    # 备份目标 SSRF（file://、云元数据）与程序目录写入被拦截
    for bad_cfg in (
        {"target": "webdav", "webdav_url": "file:///etc/passwd"},
        {"target": "webdav", "webdav_url": "http://169.254.169.254/latest/meta-data/"},
        {"target": "s3", "s3_endpoint": "http://169.254.169.254", "s3_bucket": "b", "s3_access_key": "a", "secret_key": "s"},
        {"target": "local", "local_path": os.path.join(ROOT, "static")},
    ):
        assert call(base, "PUT", "/api/platform/backup/settings", bad_cfg, S)[0] == 200
        assert call(base, "POST", "/api/platform/backup/test", {}, S)[0] == 400


def test_llm_headers_and_extra_body_block_secret_env_exfil(env):  # noqa: F811
    base, _ = env
    S = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    # headers 与 extra_body 中禁止引用 ${SECRET_KEY} 等非白名单环境变量
    assert call(base, "PUT", "/api/models/config/models/m_hdr_bad", {
        "provider": "openai", "model": "gpt-4o", "headers": {"X-Leak": "${SECRET_KEY}"},
    }, S)[0] == 400
    assert call(base, "PUT", "/api/models/config/models/m_body_bad", {
        "provider": "openai", "model": "gpt-4o", "extra_body": {"leak": "${SECRET_KEY}"},
    }, S)[0] == 400
    # 草稿测试禁止将合法环境变量请求头发送到新自定义地址
    assert call(base, "POST", "/api/models/test", {
        "draft": {"name": "m_hdr_exfil", "provider": "openai", "model": "gpt-4o",
                  "base_url": "https://api.example.com/v1", "headers": {"Authorization": "${OPENAI_API_KEY}"}},
    }, S)[0] == 400
    # 底层 _expand_env 同样阻断 SECRET_KEY
    from app.ai import gateway as gw
    os.environ["SECRET_KEY"] = "top-secret-value"
    try:
        assert gw._expand_env("${SECRET_KEY}") == ""
    finally:
        os.environ.pop("SECRET_KEY", None)


def test_overseas_ai_uses_strict_allowlist():
    from app.ai import gateway as gw
    from app.ai.providers.base import ModelConfig
    g = gw.Gateway(
        models={
            "dom": ModelConfig(name="dom", provider="qwen", model="q", region="domestic"),
            "loc": ModelConfig(name="loc", provider="ollama", model="o", region="local"),
            "ovr": ModelConfig(name="ovr", provider="openai", model="g", region="overseas"),
            "unk": ModelConfig(name="unk", provider="http", model="h", region=""),
        },
        routes={"grade": ["ovr", "unk", "dom", "loc"]},
    )
    orig = gw.school_blocks_overseas
    tok = gw.current_school.set(999)
    try:
        gw.school_blocks_overseas = lambda sid: True
        assert g.names_for("grade") == ["dom", "loc"]
    finally:
        gw.school_blocks_overseas = orig
        gw.current_school.reset(tok)


def test_csrf_missing_origin_and_basic_auth_differential(env):  # noqa: F811
    import urllib.error
    import urllib.request
    base, _ = env
    tok = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    for hdrs in (
        {"Cookie": f"hb_token={tok}", "Content-Type": "application/json"},
        {"Cookie": f"hb_token={tok}", "Authorization": "Basic Zm9vOmJhcg==", "Content-Type": "application/json"},
    ):
        req = urllib.request.Request(base + "/api/auth/login-alert/dismiss", method="POST", data=b"{}", headers=hdrs)
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(req)
        assert ei.value.code == 403


def test_mfa_setup_no_downgrade_and_login_replay_blocked():
    data = tempfile.mkdtemp(prefix="hb_m1_mfa_")
    script = textwrap.dedent("""
        from app import auth, db, mfa
        db.conn(); auth.ensure_super_admin()
        u = db.one("SELECT * FROM users WHERE login='root'")
        s1 = mfa.start_setup(u)
        mfa.finish_setup(u, mfa.totp(s1["secret"]))
        u = db.one("SELECT * FROM users WHERE id=?", u["id"])
        assert u["totp_enabled"] == 1
        # 重新发起绑定但未确认：旧 MFA 必须仍然生效，不能降级关闭
        s2 = mfa.start_setup(u)
        u2 = db.one("SELECT * FROM users WHERE id=?", u["id"])
        assert u2["totp_enabled"] == 1
        code1 = mfa.totp(s1["secret"])
        mfa.check(u2, code1)
        # 同一时间窗口重放相同动态码必须被拒绝
        u3 = db.one("SELECT * FROM users WHERE id=?", u["id"])
        try:
            mfa.check(u3, code1)
            raise SystemExit("重放动态码应被拒绝")
        except mfa.MfaRequired:
            pass
        # 确认新密钥后正式切换
        mfa.finish_setup(u3, mfa.totp(s2["secret"]))
        u4 = db.one("SELECT * FROM users WHERE id=?", u["id"])
        assert u4["totp_enabled"] == 1
        mfa.check(u4, mfa.totp(s2["secret"]))
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT,
                       env={**os.environ, "DATA_DIR": data, "SUPER_ADMIN_LOGIN": "root", "SUPER_ADMIN_PASSWORD": "root123"},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout + r.stderr


def test_scoring_migrate_preserves_v11_ungraded_subjective_items():
    data = tempfile.mkdtemp(prefix="hb_m1_t9_")
    script = textwrap.dedent("""
        from app import db, scoring
        c = db.conn()
        sid = db.insert("schools", name="T9保护校", teacher_code="T9P001", created_at=0)
        e = db.insert("exams", school_id=sid, owner_id=1, title="新考试", kind="B", created_at=0)
        db.insert("questions", exam_id=e, qno="1", qtype="solve", score=10, sort=1)
        sub = db.insert("submissions", exam_id=e, status="done", published=0, total=0, max_total=10, created_at=0)
        iid = db.insert("items", submission_id=sub, qno="1", score=None, max_score=10, subjective=1, score_source="", reviewed=1)
        # 模拟重启执行迁移：未打分空分主观题不得被误标为 teacher 或 ai_pending
        scoring.migrate(c)
        it = db.one("SELECT * FROM items WHERE id=?", iid)
        assert it["score"] is None and it["score_source"] == ""
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout + r.stderr
