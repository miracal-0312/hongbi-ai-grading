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


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def srv():
    port, data = _free_port(), tempfile.mkdtemp(prefix="hb_sec_")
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


def test_refresh_requires_relogin(srv):
    """登录后首次进入 /app 消费一次性票据；刷新或新开标签页再访问 /app 强制注销并回登录页。"""
    import http.client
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
        out_hdrs = {k.lower(): v for k, v in res.getheaders()}
        conn.close()
        return res.status, out_hdrs, sc, raw_body

    # 1. 登录签发会话 Cookie hb_token（无持久化 Max-Age）和一次性入场票据 hb_app_entry=1
    st, _, sc, body = raw_call("POST", "/api/auth/login", {"login": "root", "password": "root123"})
    assert st == 200
    tok = json.loads(body)["token"]
    hb_ck = [c for c in sc if c.startswith("hb_token=")]
    entry_ck = [c for c in sc if c.startswith("hb_app_entry=1")]
    assert hb_ck and "max-age=" not in hb_ck[0].lower()
    assert entry_ck

    # 2. 登录后首次进入 /app：放行 200，禁缓存，且立即销毁 hb_app_entry
    st, hdrs, sc, _ = raw_call("GET", "/app", headers={"Cookie": f"hb_token={tok}; hb_app_entry=1"})
    assert st == 200
    assert "no-store" in hdrs.get("cache-control", "").lower()
    assert any(c.startswith("hb_app_entry=") and ("max-age=0" in c.lower() or "1970" in c) for c in sc)

    # 3. 模拟 F5 刷新或新开标签页访问 /app（仅有 hb_token，无 hb_app_entry）：302 重定向到登录页并销毁服务端会话
    st, hdrs, sc, _ = raw_call("GET", "/app", headers={"Cookie": f"hb_token={tok}"})
    assert st == 302
    assert hdrs.get("location") == "/login?reason=refresh"
    assert any(c.startswith("hb_token=") and ("max-age=0" in c.lower() or "1970" in c) for c in sc)
    # 服务端会话已被吊销，旧 token 调用 /api/auth/me 返回 401
    assert req(srv, "GET", "/api/auth/me", None, {"Cookie": f"hb_token={tok}"})[0] == 401

    # 4. 访问 /login 时如果浏览器残留旧 Cookie，同样吊销旧会话；但 ?reason=conflict 不影响新标签页会话
    st, _, _, body = raw_call("POST", "/api/auth/login", {"login": "root", "password": "root123"})
    tok2 = json.loads(body)["token"]
    st, _, _, _ = raw_call("GET", "/login?reason=conflict", headers={"Cookie": f"hb_token={tok2}"})
    assert st == 200
    assert req(srv, "GET", "/api/auth/me", None, {"Cookie": f"hb_token={tok2}"})[0] == 200
    st, _, _, _ = raw_call("GET", "/login", headers={"Cookie": f"hb_token={tok2}"})
    assert st == 200
    assert req(srv, "GET", "/api/auth/me", None, {"Cookie": f"hb_token={tok2}"})[0] == 401

    # 5. 同浏览器带着旧 Cookie 重新登录，旧会话立刻失效
    st, _, _, body = raw_call("POST", "/api/auth/login", {"login": "root", "password": "root123"})
    tok3 = json.loads(body)["token"]
    st, _, _, body = raw_call("POST", "/api/auth/login", {"login": "root", "password": "root123"}, {"Cookie": f"hb_token={tok3}"})
    tok4 = json.loads(body)["token"]
    assert req(srv, "GET", "/api/auth/me", None, {"Cookie": f"hb_token={tok3}"})[0] == 401
    assert req(srv, "GET", "/api/auth/me", None, {"Cookie": f"hb_token={tok4}"})[0] == 200
