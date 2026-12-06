"""登录、注册（邀请码）、个人账号。"""
from __future__ import annotations

from collections import defaultdict
import threading
import time

from starlette.requests import Request
from starlette.routing import Route

from .. import auth, db, sysconf, worker
from ..ai import gateway as gw
from .common import body, me, ok

_LOGIN_WINDOW = 300.0
_LOGIN_LIMIT = 10
_LOGIN_ACCT_LIMIT = 15
_LOGIN_IP_LIMIT = 100
_REG_FAIL_LIMIT = 15
_REG_TOTAL_LIMIT = 40


def _login_rate_limited(key: str, limit: int = _LOGIN_LIMIT) -> bool:
    return sysconf.rate_limited("login", key, limit, _LOGIN_WINDOW)


def _record_login_fail(key: str) -> None:
    sysconf.record_rate("login", key, _LOGIN_WINDOW)


def _clear_login_fail(key: str) -> None:
    sysconf.clear_rate("login", key)


async def config(request: Request):
    g = gw.gateway
    sc = sysconf.system()
    return ok({"site_name": sc["site_name"], "notice": sc["notice"],
               "register": {r: sc[f"allow_register_{r}"] for r in ("teacher", "student", "parent")},
               "ai": g.enabled("grade"), "solve": g.enabled("solve"), "models": {t: g.routes.get(t, []) for t in gw.TASKS},
               "queue": worker.pending(), "demo": bool(db.one("SELECT id FROM schools WHERE name LIKE '【演示】%' AND status='active'"))})


async def login(request: Request):
    try:
        b = await body(request)
    except ValueError as e:
        return auth.err(400, str(e))
    name = str(b.get("login", "")).strip()
    ip = sysconf.client_ip(request)
    rkey = f"{ip}:{name.lower()}"
    akey = f"acct:{name.lower()}"
    if (
        _login_rate_limited(rkey, _LOGIN_LIMIT)
        or (name and _login_rate_limited(akey, _LOGIN_ACCT_LIMIT))
        or _login_rate_limited(f"ip:{ip}", _LOGIN_IP_LIMIT)
    ):
        return auth.err(429, "登录失败次数过多，请 5 分钟后再试")
    try:
        tok, user = auth.login(name, b.get("password", ""))
    except PermissionError as e:
        _record_login_fail(rkey)
        if name:
            _record_login_fail(akey)
        _record_login_fail(f"ip:{ip}")
        u = db.one("SELECT * FROM users WHERE login=?", name)
        sysconf.audit(request if not u else _with_user(request, u), "login_failed", name, str(e), ok=False)
        return auth.err(401, str(e))
    _clear_login_fail(rkey)
    if name:
        _clear_login_fail(akey)
    u_row = db.one("SELECT * FROM users WHERE id=?", user["id"])
    prev_ip = u_row.get("last_login_ip") or ""
    ip_changed = bool(prev_ip and ip and prev_ip != ip)
    db.update("users", "id=?", (user["id"],), last_login_ip=ip, last_login_at=db.now())
    detail = f"新 IP 登录（上次 {prev_ip}）" if ip_changed else ""
    sysconf.audit(_with_user(request, u_row), "login", user["login"], detail)
    resp = ok({"token": tok, "user": user, "ip_changed": ip_changed, "prev_ip": prev_ip if ip_changed else ""})
    auth.set_auth_cookie(resp, tok, request)
    return resp


def _with_user(request: Request, u: dict) -> Request:
    request.state.user = u
    return request


async def register(request: Request):
    """自助注册。teacher：学校教师邀请码；student：班级邀请码 + 学号 + 姓名；parent：无需邀请码，注册后绑定孩子。"""
    ip = sysconf.client_ip(request)
    if (
        sysconf.rate_limited("reg_fail", ip, _REG_FAIL_LIMIT, _LOGIN_WINDOW)
        or sysconf.rate_limited("reg_total", ip, _REG_TOTAL_LIMIT, _LOGIN_WINDOW)
    ):
        return auth.err(429, "注册操作过于频繁，请 5 分钟后再试")
    try:
        b = await body(request)
        role = b.get("role")
        if role in ("teacher", "student", "parent") and not sysconf.system()[f"allow_register_{role}"]:
            raise ValueError(f"暂未开放{auth.ROLES[role]}自助注册，请联系管理员")
        code = str(b.get("code", "")).strip().upper()
        name = str(b.get("name", "")).strip()
        if role == "teacher":
            sch = db.one("SELECT * FROM schools WHERE teacher_code=? AND status='active'", code)
            if not sch:
                raise ValueError("学校邀请码不正确")
            uid = auth.create_user("teacher", b.get("login"), b.get("password"), name, sch["id"], b.get("phone", ""))
        elif role == "student":
            cls = db.one("SELECT * FROM classes WHERE invite_code=?", code)
            if not cls:
                raise ValueError("班级邀请码不正确")
            if not auth.school_active(cls["school_id"]):
                raise ValueError("所在学校已停用，暂不能注册")
            no = str(b.get("student_no", "")).strip()
            if not no:
                raise ValueError("请填写学号")
            st = db.one("SELECT * FROM students WHERE school_id=? AND student_no=?", cls["school_id"], no)
            if st and st["user_id"]:
                raise ValueError("这个学号已经注册过账号，如忘记密码请联系老师")
            if st and st["class_id"] is not None and st["class_id"] != cls["id"]:
                raise ValueError("该学号已属于本校其他班级，请核对班级邀请码或联系老师")
            if st and st["name"] != name:
                raise ValueError("学号和姓名与名单不一致，请联系老师")
            if not st and cls.get("strict_roster"):
                raise ValueError("该班级已开启仅限名单内学生注册，请联系班主任先导入你的学号")
            if cls.get("archived"):
                raise ValueError("该班级已归档/毕业，暂不接受新学生注册")
            with db.tx():
                uid = auth.create_user("student", b.get("login"), b.get("password"), name, cls["school_id"])
                if st:
                    db.update("students", "id=?", (st["id"],), user_id=uid, class_id=st["class_id"] or cls["id"])
                else:
                    db.insert("students", school_id=cls["school_id"], class_id=cls["id"], user_id=uid, student_no=no, name=name,
                              bind_code=auth.new_code(8, "students", "bind_code"))
        elif role == "parent":
            st = None
            if code:
                st = db.one("SELECT id, school_id FROM students WHERE bind_code=?", code)
                if not st:
                    raise ValueError("家长绑定码不正确，请核对或留空稍后绑定")
                if not auth.school_active(st["school_id"]):
                    raise ValueError("孩子所在学校已停用，暂不能绑定")
                if db.one("SELECT COUNT(*) AS n FROM parent_links WHERE student_id=?", st["id"])["n"] >= 6:
                    raise ValueError("该学生已达到最大绑定家长数上限（6人），请联系班主任")
            with db.tx():
                uid = auth.create_user("parent", b.get("login"), b.get("password"), name, None, b.get("phone", ""))
                if st:
                    db.insert("parent_links", parent_id=uid, student_id=st["id"], relation=str(b.get("relation") or "家长")[:10], created_at=db.now())
        else:
            raise ValueError("请选择注册身份")
    except ValueError as e:
        sysconf.record_rate("reg_fail", ip, _LOGIN_WINDOW)
        return auth.err(400, str(e))
    sysconf.record_rate("reg_total", ip, _LOGIN_WINDOW)
    u = db.one("SELECT * FROM users WHERE id=?", uid)
    sysconf.audit(_with_user(request, u), "register", u["login"], auth.ROLES[u["role"]])
    tok = auth.issue_token(u)
    resp = ok({"token": tok, "user": auth.public_user(u)})
    auth.set_auth_cookie(resp, tok, request)
    return resp


@auth.require()
async def whoami(request: Request):
    u = me(request)
    pub = auth.public_user(u)
    pub["last_login_ip"] = u.get("last_login_ip") or ""
    pub["last_login_at"] = u.get("last_login_at") or 0
    # X-3：平台管理员与校长最近一次登录 IP 变化时给出异常登录安全提醒
    if u["role"] == "super" or (u["role"] in ("admin", "teacher") and auth.staff_capabilities(u)["is_principal"]):
        rec = db.q("SELECT ip, ts FROM audit_logs WHERE user_id=? AND action='login' AND ok=1 ORDER BY id DESC LIMIT 2", u["id"])
        if len(rec) >= 2 and rec[0].get("ip") and rec[1].get("ip") and rec[0]["ip"] != rec[1]["ip"]:
            pub["login_alert"] = {"cur_ip": rec[0]["ip"], "prev_ip": rec[1]["ip"], "cur_at": rec[0]["ts"], "prev_at": rec[1]["ts"]}
    resp = ok(pub)
    tok = auth.token_of(request)
    if tok and request.cookies.get("hb_token") != tok:
        auth.set_auth_cookie(resp, tok, request)
    return resp


@auth.require()
async def logout(request: Request):
    db.run("DELETE FROM sessions WHERE token=?", auth.token_of(request))
    resp = ok()
    auth.clear_auth_cookie(resp)
    return resp


@auth.require()
async def change_password(request: Request):
    b = await body(request)
    u = me(request)
    if not auth.check_password(b.get("old", ""), u["password_hash"]):
        raise ValueError("原密码不正确")
    auth.validate_password(b.get("new", ""))
    db.update("users", "id=?", (u["id"],), password_hash=auth.hash_password(b["new"]), token_version=u["token_version"] + 1)
    u = db.one("SELECT * FROM users WHERE id=?", u["id"])
    sysconf.audit(request, "password_change", u["login"])
    tok = auth.issue_token(u)
    resp = ok({"token": tok})   # 其他设备上的登录失效
    auth.set_auth_cookie(resp, tok, request)
    return resp


@auth.require()
async def update_profile(request: Request):
    b = await body(request)
    u = me(request)
    fields = {}
    if b.get("name", "").strip() and u["role"] != "student":   # 学生姓名以名单为准
        fields["name"] = b["name"].strip()
    if "phone" in b:
        fields["phone"] = str(b["phone"]).strip()
    db.update("users", "id=?", (u["id"],), **fields)
    return ok(auth.public_user(db.one("SELECT * FROM users WHERE id=?", u["id"])))


routes = [
    Route("/api/config", config),
    Route("/api/auth/login", login, methods=["POST"]),
    Route("/api/auth/register", register, methods=["POST"]),
    Route("/api/auth/me", whoami),
    Route("/api/auth/logout", logout, methods=["POST"]),
    Route("/api/auth/password", change_password, methods=["POST"]),
    Route("/api/auth/profile", update_profile, methods=["PATCH"]),
]
