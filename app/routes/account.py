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

_LOGIN_FAILS: dict[str, list[float]] = defaultdict(list)
_LOGIN_LOCK = threading.Lock()
_LOGIN_WINDOW = 300.0
_LOGIN_LIMIT = 10
_LOGIN_IP_LIMIT = 100


def _login_rate_limited(key: str, limit: int = _LOGIN_LIMIT) -> bool:
    now = time.monotonic()
    with _LOGIN_LOCK:
        ts = [t for t in _LOGIN_FAILS[key] if now - t < _LOGIN_WINDOW]
        if ts:
            _LOGIN_FAILS[key] = ts
        else:
            _LOGIN_FAILS.pop(key, None)
        return len(ts) >= limit


def _record_login_fail(key: str) -> None:
    now = time.monotonic()
    with _LOGIN_LOCK:
        _LOGIN_FAILS[key] = [t for t in _LOGIN_FAILS[key] if now - t < _LOGIN_WINDOW] + [now]


def _clear_login_fail(key: str) -> None:
    with _LOGIN_LOCK:
        _LOGIN_FAILS.pop(key, None)


async def config(request: Request):
    g = gw.gateway
    sc = sysconf.system()
    return ok({"site_name": sc["site_name"], "notice": sc["notice"],
               "register": {r: sc[f"allow_register_{r}"] for r in ("teacher", "student", "parent")},
               "ai": g.enabled("grade"), "solve": g.enabled("solve"), "models": {t: g.routes.get(t, []) for t in gw.TASKS},
               "queue": worker.pending(), "demo": bool(db.one("SELECT id FROM schools WHERE name LIKE '【演示】%'"))})


async def login(request: Request):
    b = await body(request)
    name = str(b.get("login", "")).strip()
    ip = sysconf.client_ip(request)
    rkey = f"{ip}:{name.lower()}"
    if _login_rate_limited(rkey, _LOGIN_LIMIT) or _login_rate_limited(f"ip:{ip}", _LOGIN_IP_LIMIT):
        return auth.err(429, "登录失败次数过多，请 5 分钟后再试")
    try:
        tok, user = auth.login(name, b.get("password", ""))
    except PermissionError as e:
        _record_login_fail(rkey)
        _record_login_fail(f"ip:{ip}")
        u = db.one("SELECT * FROM users WHERE login=?", name)
        sysconf.audit(request if not u else _with_user(request, u), "login_failed", name, str(e), ok=False)
        return auth.err(401, str(e))
    _clear_login_fail(rkey)
    sysconf.audit(_with_user(request, db.one("SELECT * FROM users WHERE id=?", user["id"])), "login", user["login"])
    return ok({"token": tok, "user": user})


def _with_user(request: Request, u: dict) -> Request:
    request.state.user = u
    return request


async def register(request: Request):
    """自助注册。teacher：学校教师邀请码；student：班级邀请码 + 学号 + 姓名；parent：无需邀请码，注册后绑定孩子。"""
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
            no = str(b.get("student_no", "")).strip()
            if not no:
                raise ValueError("请填写学号")
            st = db.one("SELECT * FROM students WHERE school_id=? AND student_no=?", cls["school_id"], no)
            if st and st["user_id"]:
                raise ValueError("这个学号已经注册过账号，如忘记密码请联系老师")
            if st and st["name"] != name:
                raise ValueError("学号和姓名与名单不一致，请联系老师")
            with db.tx():
                uid = auth.create_user("student", b.get("login"), b.get("password"), name, cls["school_id"])
                if st:
                    db.update("students", "id=?", (st["id"],), user_id=uid, class_id=st["class_id"] or cls["id"])
                else:
                    db.insert("students", school_id=cls["school_id"], class_id=cls["id"], user_id=uid, student_no=no, name=name,
                              bind_code=auth.new_code(8, "students", "bind_code"))
        elif role == "parent":
            uid = auth.create_user("parent", b.get("login"), b.get("password"), name, None, b.get("phone", ""))
            if code:
                st = db.one("SELECT id FROM students WHERE bind_code=?", code)
                if st:
                    db.insert("parent_links", parent_id=uid, student_id=st["id"], relation=b.get("relation") or "家长", created_at=db.now())
        else:
            raise ValueError("请选择注册身份")
    except ValueError as e:
        return auth.err(400, str(e))
    u = db.one("SELECT * FROM users WHERE id=?", uid)
    sysconf.audit(_with_user(request, u), "register", u["login"], auth.ROLES[u["role"]])
    return ok({"token": auth.issue_token(u), "user": auth.public_user(u)})


@auth.require()
async def whoami(request: Request):
    return ok(auth.public_user(me(request)))


@auth.require()
async def logout(request: Request):
    db.run("DELETE FROM sessions WHERE token=?", auth.token_of(request))
    return ok()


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
    return ok({"token": auth.issue_token(u)})   # 其他设备上的登录失效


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
