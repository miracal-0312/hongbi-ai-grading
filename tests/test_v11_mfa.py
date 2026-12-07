"""v1.1 T17：二次验证——平台管理员和校长强制绑定，动态码 / 恢复码登录，输错计入限流，平台管理员重置。"""
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

from app import mfa
from tests.test_roles import ROOT, call
from tests.test_v11_scoring import _free_port


def test_totp_known_vector():
    # RFC 6238 附录 B 的 SHA1 测试密钥（ASCII "12345678901234567890"），取后 6 位
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert mfa.totp(secret, 59) == "287082" and mfa.totp(secret, 1111111109) == "081804"
    assert mfa.verify_code(secret, "081804", 1111111109 + 30) and not mfa.verify_code(secret, "081804", 1111111109 + 90)
    plain, hashed = mfa.new_recovery()
    assert len(plain) == 10 and len(set(hashed)) == 10


@pytest.fixture(scope="module")
def strict():
    port, data = _free_port(), tempfile.mkdtemp(prefix="hb_mfa_")
    env = {**os.environ, "DATA_DIR": data, "SUPER_ADMIN_LOGIN": "root", "SUPER_ADMIN_PASSWORD": "root123",
           "MODELS_FILE": os.path.join(data, "none.json"), "MFA_ENFORCE": "1"}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
                         cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/healthz")
            break
        except Exception:
            time.sleep(0.1)
    yield base
    p.terminate()


def _bind(base, tok):
    s = call(base, "POST", "/api/account/2fa/setup", {}, tok)[1]
    assert s["uri"].startswith("otpauth://totp/") and s["qr"]
    assert call(base, "POST", "/api/account/2fa/confirm", {"code": "000000" if mfa.totp(s["secret"]) != "000000" else "111111"}, tok)[0] == 400
    r = call(base, "POST", "/api/account/2fa/confirm", {"code": mfa.totp(s["secret"])}, tok)
    assert r[0] == 200 and len(r[1]["recovery_codes"]) == 10
    return s["secret"], r[1]["recovery_codes"]


def test_enforced_flow(strict):
    base = strict
    st, d = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})
    assert st == 200 and d["user"]["mfa_setup_required"]
    R = d["token"]
    st, d = call(base, "GET", "/api/platform/schools", None, R)
    assert st == 403 and d["code"] == "mfa_setup_required"            # 绑定前只能访问绑定页面
    secret, codes = _bind(base, R)
    assert call(base, "GET", "/api/platform/schools", None, R)[0] == 200
    # 再登录：必须输入动态码
    st, d = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})
    assert st == 401 and d["code"] == "mfa_required"
    st, d = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123", "otp": "123456" if mfa.totp(secret) != "123456" else "654321"})
    assert st == 401 and d["code"] == "mfa_required"
    st, d = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123", "otp": mfa.totp(secret)})
    assert st == 200
    R = d["token"]
    # 恢复码只能用一次
    assert call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123", "otp": codes[0]})[0] == 200
    assert call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123", "otp": codes[0]})[0] == 401
    assert call(base, "GET", "/api/account/2fa", None, R)[1]["recovery_left"] == 9
    # 平台管理员不能关闭
    assert call(base, "POST", "/api/account/2fa/disable", {"code": mfa.totp(secret)}, R)[0] == 403

    # 校长：首次登录要求绑定；普通老师可选
    call(base, "POST", "/api/platform/schools", {"name": "二次验证校", "admin_login": "mfa_prin", "admin_password": "Abc12345", "admin_name": "校长",
                                                 "stages": ["junior"], "edu_system": "63"}, R)
    st, d = call(base, "POST", "/api/auth/login", {"login": "mfa_prin", "password": "Abc12345"})
    P = d["token"]
    assert d["user"]["mfa_setup_required"] and call(base, "GET", "/api/school/overview", None, P)[0] == 403
    psecret, _ = _bind(base, P)
    assert call(base, "GET", "/api/school/overview", None, P)[0] == 200
    call(base, "POST", "/api/school/teachers", {"login": "mfa_t", "password": "Abc12345", "name": "老师", "classes": []}, P)
    st, d = call(base, "POST", "/api/auth/login", {"login": "mfa_t", "password": "Abc12345"})
    assert st == 200 and not d["user"]["mfa_setup_required"]
    T = d["token"]
    assert call(base, "GET", "/api/exams", None, T)[0] == 200
    tsecret, _ = _bind(base, T)                                         # 自愿开启，也可以关闭
    assert call(base, "POST", "/api/account/2fa/disable", {"code": mfa.totp(tsecret)}, T)[0] == 200

    # 平台管理员重置校长的二次验证：校长被下线，重新登录后要重新绑定
    pid = next(u["id"] for u in call(base, "GET", "/api/platform/users?q=mfa_prin", None, R)[1]["rows"])
    assert call(base, "POST", f"/api/platform/users/{pid}/2fa/reset", {}, R)[0] == 200
    assert call(base, "GET", "/api/school/overview", None, P)[0] == 401
    st, d = call(base, "POST", "/api/auth/login", {"login": "mfa_prin", "password": "Abc12345"})
    assert st == 200 and d["user"]["mfa_setup_required"]

    # 动态码输错计入登录限流
    for _ in range(9):
        call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123", "otp": "000001"})
    st, d = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123", "otp": mfa.totp(secret)})
    assert st == 429
