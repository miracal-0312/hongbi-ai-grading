"""安全加固回归测试：XSS 校验、安全响应头、CSRF、防爆破限流、SSRF/环境变量防护、CSV 注入、DoS 与权限隔离。"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import pytest

from app.ai.providers.base import validate_outbound_url
from app.routes.common import csv_cell
from app.vision import sheet as SH

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


_SRV_DATA = {}


def srv_data_dir():
    return _SRV_DATA["dir"]


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def srv():
    port, data = _free_port(), tempfile.mkdtemp(prefix="hb_sec_")
    _SRV_DATA["dir"] = data
    env = {
        **os.environ,
        "DATA_DIR": data,
        "SUPER_ADMIN_LOGIN": "root",
        "SUPER_ADMIN_PASSWORD": "root123",
        "MODELS_FILE": os.path.join(data, "none.json"),
    }
    p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/healthz")
            break
        except Exception:
            time.sleep(0.1)
    yield base
    p.terminate()
    p.wait(5)


def req(base, method, path, data=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    raw = data if isinstance(data, (bytes, bytearray)) else (json.dumps(data).encode() if data is not None else None)
    r = urllib.request.Request(base + path, data=raw, method=method, headers=h)
    try:
        with urllib.request.urlopen(r) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def test_security_headers_and_malformed_login_json(srv):
    st, hdrs, _ = req(srv, "GET", "/login")
    assert st == 200
    lh = {k.lower(): v for k, v in hdrs.items()}
    assert lh.get("x-content-type-options") == "nosniff"
    assert lh.get("x-frame-options") == "DENY"
    assert "default-src 'self'" in lh.get("content-security-policy", "")

    st_bad, _, _ = req(srv, "POST", "/api/auth/login", b"{not-json")
    assert st_bad == 400


def test_csrf_guard_blocks_cross_site_cookie_writes(srv):
    st, _, body = req(srv, "POST", "/api/auth/login", {"login": "root", "password": "root123"})
    assert st == 200
    tok = json.loads(body)["token"]
    st_csrf, _, _ = req(
        srv, "POST", "/api/platform/schools",
        {"name": "跨站学校", "admin_login": "cs_adm", "admin_password": "password123", "admin_name": "x"},
        {"Cookie": f"hb_token={tok}", "Origin": "https://evil.example.com"},
    )
    assert st_csrf == 403
    st_sfs, _, _ = req(
        srv, "POST", "/api/platform/schools",
        {"name": "跨站学校2", "admin_login": "cs_adm2", "admin_password": "password123", "admin_name": "x"},
        {"Cookie": f"hb_token={tok}", "Sec-Fetch-Site": "cross-site"},
    )
    assert st_sfs == 403


def test_account_ratelimit_survives_xff_rotation(srv):
    from app import ratelimit
    for i in range(ratelimit.ACCOUNT_LIMIT):   # v0.9.1 统一由 app/ratelimit.py 管理：同账号 30 次 / 15 分钟
        st, _, _ = req(
            srv, "POST", "/api/auth/login",
            {"login": "brute_target_user", "password": f"wrong_{i}"},
            {"X-Forwarded-For": f"198.51.100.{i + 1}"},
        )
        assert st == 401
    st_blk, _, _ = req(
        srv, "POST", "/api/auth/login",
        {"login": "brute_target_user", "password": "wrong_final"},
        {"X-Forwarded-For": "198.51.100.200"},
    )
    assert st_blk == 429


def test_ssrf_and_env_ref_guards(srv):
    for bad in (
        "http://127.0.0.1:8000/healthz",
        "http://localhost:3000/v1",
        "http://10.0.0.1/v1",
        "http://192.168.1.1/v1",
        "http://172.16.0.1/v1",
        "http://[::1]:8000/v1",
        "http://169.254.169.254/latest",
        "http://2130706433/v1",
        "file:///etc/passwd",
    ):
        with pytest.raises(ValueError):
            validate_outbound_url(bad, allow_private=False, resolve_dns=False)

    st, _, body = req(srv, "POST", "/api/auth/login", {"login": "root", "password": "root123"})
    assert st == 200
    tok = json.loads(body)["token"]
    h = {"Authorization": "Bearer " + tok}
    assert req(srv, "PUT", "/api/models/config/models/m_badenv",
               {"provider": "openai", "model": "gpt-4o", "api_key": "${SECRET_KEY}"}, h)[0] == 400
    assert req(srv, "POST", "/api/models/test",
               {"draft": {"name": "m_exfil", "provider": "openai", "model": "gpt-4o",
                          "base_url": "https://api.example.com/v1", "api_key": "${OPENAI_API_KEY}"}}, h)[0] == 400


def test_regions_questions_xss_and_file_query_token(srv):
    tok = json.loads(req(srv, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[2])["token"]
    sh = {"Authorization": "Bearer " + tok}
    sc_id = json.loads(req(srv, "POST", "/api/platform/schools", {
        "name": "安全测试校", "admin_login": "sec_adm", "admin_password": "password123", "admin_name": "管",
    }, sh)[2])["id"]
    adm_tok = json.loads(req(srv, "POST", "/api/auth/login", {"login": "sec_adm", "password": "password123"})[2])["token"]
    ah = {"Authorization": "Bearer " + adm_tok}
    cid = json.loads(req(srv, "POST", "/api/school/classes", {"name": "高一1班", "grade": "高一"}, ah)[2])["id"]
    req(srv, "POST", "/api/school/teachers", {
        "login": "sec_t1", "password": "password123", "name": "张老师",
        "classes": [{"class_id": cid, "subject": "数学", "is_head": True}],
    }, ah)
    t_tok = json.loads(req(srv, "POST", "/api/auth/login", {"login": "sec_t1", "password": "password123"})[2])["token"]
    th = {"Authorization": "Bearer " + t_tok}
    eid = json.loads(req(srv, "POST", "/api/exams", {"title": "安全测", "subject": "数学", "kind": "A", "class_ids": [cid]}, th)[2])["id"]
    exam = json.loads(req(srv, "GET", f"/api/exams/{eid}", None, th)[2])
    tpl_img = "/" + exam["pages"][0]["image"]

    # /files/ 不再接受 ?token= 查询参数
    assert req(srv, "GET", f"{tpl_img}?token={t_tok}")[0] == 401
    assert req(srv, "GET", tpl_img, None, th)[0] == 200

    # 拒绝非法 kind 与含 HTML 标签的 qno
    assert req(srv, "PUT", f"/api/exams/{eid}/regions", {
        "regions": [{"page_no": 1, "qno": "1", "kind": "solve\"><img src=x onerror=alert(1)>", "bbox": [0.1, 0.1, 0.2, 0.2]}],
    }, th)[0] == 400
    assert req(srv, "PUT", f"/api/exams/{eid}/questions", {
        "questions": [{"qno": "<script>alert(1)</script>", "qtype": "solve", "score": 10}],
    }, th)[0] == 400

    # 家长绑定码限流
    p_tok = json.loads(req(srv, "POST", "/api/auth/register", {
        "role": "parent", "login": "sec_p1", "password": "password123", "name": "家长甲",
    })[2])["token"]
    ph = {"Authorization": "Bearer " + p_tok}
    for _ in range(10):
        assert req(srv, "POST", "/api/parent/bind", {"code": "WRONG999"}, ph)[0] == 400
    assert req(srv, "POST", "/api/parent/bind", {"code": "WRONG999"}, ph)[0] == 429

    # 禁用演示学校后 /api/config 返回 demo=False
    assert json.loads(req(srv, "GET", "/api/config")[2])["demo"] is False


def test_layout_dos_and_csv_sanitization():
    with pytest.raises(ValueError):
        SH.Layout.from_dict({"choice": 9999})
    with pytest.raises(ValueError):
        SH.Layout.from_dict({"solve": [60] * 100})
    with pytest.raises(ValueError):
        SH.Layout.from_dict({"solve": [5000]})

    assert csv_cell("=CMD|' /C calc'!A0").startswith("'")
    assert csv_cell("+1+1").startswith("'")
    assert csv_cell("-2+3").startswith("'")
    assert csv_cell("@SUM(1,2)").startswith("'")
    assert csv_cell("王芳") == "王芳"
    assert csv_cell(98.5) == 98.5


def test_no_auto_login_into_previous_account(srv):
    """防止别人打开网站就进入上一个人的账号：
    默认会话级 Cookie（关闭浏览器即失效）；打开登录页即注销旧会话；刷新 /app 不再强制重登；
    勾选“保持登录”才发持久 Cookie；闲置超时由服务端判定，后台轮询不算操作。"""
    import http.client
    import sqlite3
    import urllib.parse

    u = urllib.parse.urlparse(srv)

    def raw_call(method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
        hdrs = dict(headers or {})
        data = None
        if isinstance(body, dict):
            data = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=hdrs)
        res = conn.getresponse()
        raw_body = res.read()
        sc = res.headers.get_all("Set-Cookie") or []
        conn.close()
        return res.status, sc, raw_body

    def me(tok, extra=None):
        st, _, b = req(srv, "GET", "/api/auth/me", None, {"Cookie": f"hb_token={tok}", **(extra or {})})
        return st, None, (json.loads(b) if st == 200 else {})

    # 1. 默认登录：会话级 Cookie（无 Max-Age），关闭浏览器即失效
    st, sc, body = raw_call("POST", "/api/auth/login", {"login": "root", "password": "root123"})
    assert st == 200
    tok = json.loads(body)["token"]
    ck = [c for c in sc if c.startswith("hb_token=")][0].lower()
    assert "max-age=" not in ck and "expires=" not in ck
    assert me(tok)[2]["remember"] is False and me(tok)[2]["idle_minutes"] == 30

    # 2. 刷新 / 新开标签页访问 /app：正常打开，会话不受影响
    for _ in range(2):
        st, _, _ = raw_call("GET", "/app", headers={"Cookie": f"hb_token={tok}"})
        assert st == 200
    assert me(tok)[0] == 200

    # 3. 打开登录页：注销本浏览器的旧会话，不会自动进入上一个人的账号
    st, sc, _ = raw_call("GET", "/login", headers={"Cookie": f"hb_token={tok}"})
    assert st == 200
    assert any(c.startswith("hb_token=") and ("max-age=0" in c.lower() or "1970" in c) for c in sc)
    assert me(tok)[0] == 401

    # 4. 勾选“保持登录”：持久 Cookie，且不受闲置退出限制
    st, sc, body = raw_call("POST", "/api/auth/login", {"login": "root", "password": "root123", "remember": True})
    tok_r = json.loads(body)["token"]
    assert "max-age=" in [c for c in sc if c.startswith("hb_token=")][0].lower()
    assert me(tok_r)[2]["remember"] is True and me(tok_r)[2]["idle_minutes"] == 0

    # 5. 闲置超时：服务端按最后操作时间判定；后台轮询（X-Background）不会刷新最后操作时间
    st, _, body = raw_call("POST", "/api/auth/login", {"login": "root", "password": "root123"})
    tok_i = json.loads(body)["token"]
    db_path = os.path.join(srv_data_dir(), "hongbi.db")
    with sqlite3.connect(db_path) as c:
        c.execute("UPDATE sessions SET last_seen=last_seen-1700 WHERE token=?", (tok_i,))
        c.execute("UPDATE sessions SET last_seen=last_seen-4000 WHERE token=?", (tok_r,))
    assert me(tok_i, {"X-Background": "1"})[0] == 200      # 还没到 30 分钟
    with sqlite3.connect(db_path) as c:
        last = c.execute("SELECT last_seen FROM sessions WHERE token=?", (tok_i,)).fetchone()[0]
        c.execute("UPDATE sessions SET last_seen=? WHERE token=?", (last - 200, tok_i))
    assert me(tok_i, {"X-Background": "1"})[0] == 401      # 超过 30 分钟无操作，自动退出
    assert me(tok_r)[0] == 200                              # 保持登录的会话不受影响
