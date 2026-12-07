"""登录、注册（邀请码）、个人账号。"""
from __future__ import annotations

from starlette.requests import Request
from starlette.routing import Route

from .. import auth, campus, db, ratelimit, sysconf, worker
from ..ai import gateway as gw
from .common import body, me, ok

# 登录限流见 app/ratelimit.py；注册按 IP 限流（全班同时注册共用一个出口 IP，总量阈值不能太低）
_REG_WINDOW = 300.0
_REG_FAIL_LIMIT = 30
_REG_TOTAL_LIMIT = 200


async def config(request: Request):
    g = gw.gateway
    sc = sysconf.system()
    return ok({"site_name": sc["site_name"], "notice": sc["notice"],
               "register": {r: sc[f"allow_register_{r}"] for r in ("teacher", "student", "parent")},
               "allow_remember": bool(sc.get("allow_remember", True)), "session_days": int(sc.get("session_days") or 14), "idle_minutes": int(sc.get("idle_minutes") or 0),
               "ai": g.enabled("grade"), "solve": g.enabled("solve"), "models": {t: g.routes.get(t, []) for t in gw.TASKS},
               "queue": worker.pending(), "demo": bool(db.one("SELECT id FROM schools WHERE name LIKE '【演示】%' AND status='active'"))})


async def login(request: Request):
    try:
        b = await body(request)
    except ValueError as e:
        return auth.err(400, str(e))
    name = str(b.get("login", "")).strip()
    ip = sysconf.client_ip(request)
    blocked = ratelimit.check_login(ip, name)
    if blocked:
        return auth.err(429, blocked)
    try:
        remember = b.get("remember") in (True, 1, "1", "on", "true")
        tok, user = auth.login(name, b.get("password", ""), remember)
    except PermissionError as e:
        ratelimit.record_failure(ip, name)
        u = db.one("SELECT * FROM users WHERE login=?", name)
        sysconf.audit(request if not u else _with_user(request, u), "login_failed", name, str(e), ok=False)
        return auth.err(401, str(e))
    ratelimit.record_success(ip, name)
    u_row = db.one("SELECT * FROM users WHERE id=?", user["id"])
    prev_ip = u_row.get("last_login_ip") or ""
    ip_changed = bool(prev_ip and ip and prev_ip != ip)
    db.update("users", "id=?", (user["id"],), last_login_ip=ip, last_login_at=db.now())
    if ip_changed and (u_row["role"] == "super" or (u_row["role"] in ("admin", "teacher") and auth.staff_capabilities(u_row)["is_principal"])):
        # 新 IP 登录提醒：显示给这个账号的其他会话（也就是本人），而不是触发提醒的这次登录
        db.update("users", "id=?", (user["id"],), login_alert={"ip": ip, "prev_ip": prev_ip, "at": db.now(), "tok": _tok_hash(tok)})
    detail = f"新 IP 登录（上次 {prev_ip}）" if ip_changed else ""
    sysconf.audit(_with_user(request, u_row), "login", user["login"], detail)
    old_ck = request.cookies.get("hb_token", "").strip()
    if old_ck and old_ck != tok:
        db.run("DELETE FROM sessions WHERE token=?", old_ck)
    resp = ok({"token": tok, "user": user, "ip_changed": ip_changed, "prev_ip": prev_ip if ip_changed else ""})
    auth.set_auth_cookie(resp, tok, request)
    return resp


def _tok_hash(tok: str) -> str:
    import hashlib
    return hashlib.sha256(tok.encode()).hexdigest()[:16]


def _with_user(request: Request, u: dict) -> Request:
    request.state.user = u
    return request


async def register(request: Request):
    """自助注册。teacher：学校教师邀请码；student：班级邀请码 + 学号 + 姓名；parent：无需邀请码，注册后绑定孩子。"""
    ip = sysconf.client_ip(request)
    if (
        sysconf.rate_limited("reg_fail", ip, _REG_FAIL_LIMIT, _REG_WINDOW)
        or sysconf.rate_limited("reg_total", ip, _REG_TOTAL_LIMIT, _REG_WINDOW)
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
            if cls.get("archived"):
                raise ValueError("该班级已归档/毕业，暂不接受新学生注册")
            st = db.one("SELECT * FROM students WHERE school_id=? AND student_no=?", cls["school_id"], no)
            strict = bool(cls.get("strict_roster"))
            act = str(b.get("activation_code", "")).strip().upper()
            # 统一的报错：不透露“这个学号是否存在、属于哪个班、姓名对不对”，防止同学之间逐个试探后冒领档案
            mismatch = "学号、姓名" + ("或激活码" if strict else "") + "与班级名单不一致，请核对后重试，或联系班主任"
            if st and st["user_id"] and st["class_id"] == cls["id"] and st["name"] == name:
                raise ValueError("这个学号已经注册过账号。如果不是你本人注册的，请马上告诉班主任；忘记密码也请联系班主任重置")
            if st and (st["user_id"] or (st["class_id"] is not None and st["class_id"] != cls["id"]) or st["name"] != name):
                raise ValueError(mismatch)
            if st and (st.get("enroll_status") or "active") != "active":
                raise ValueError("这名学生的学籍状态不是在读，不能注册账号。如有疑问请联系班主任")
            if strict:
                # 严格名单：只能认领老师预先导入的档案，并且要输入老师单独发给每个学生的激活码
                if not st or not act or act != (st.get("activation_code") or "").upper():
                    raise ValueError(mismatch)
            with db.tx():
                uid = auth.create_user("student", b.get("login"), b.get("password"), name, cls["school_id"])
                if st:
                    db.update("students", "id=?", (st["id"],), user_id=uid, class_id=st["class_id"] or cls["id"], activation_code="")
                else:
                    from .. import people
                    new_st = db.insert("students", school_id=cls["school_id"], class_id=cls["id"], user_id=uid, student_no=no, name=name,
                                       bind_code=auth.new_code(8, "students", "bind_code"), enroll_status="active",
                                       cohort=people.cohort_of_class(cls))
                    campus.record_class_history(new_st, cls["school_id"], cls["id"], no, "自助注册建档")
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
                    from .. import people
                    people.link_parent(uid, st["id"], str(b.get("relation") or "家长"), "register")
                    db.update("students", "id=?", (st["id"],), bind_code=auth.new_code(8, "students", "bind_code"))   # 绑定码用后即换
        else:
            raise ValueError("请选择注册身份")
    except ValueError as e:
        sysconf.record_rate("reg_fail", ip, _REG_WINDOW)
        return auth.err(400, str(e))
    sysconf.record_rate("reg_total", ip, _REG_WINDOW)
    u = db.one("SELECT * FROM users WHERE id=?", uid)
    sysconf.audit(_with_user(request, u), "register", u["login"], auth.ROLES[u["role"]])
    if role == "parent" and st:
        stn = db.one("SELECT name, school_id FROM students WHERE id=?", st["id"])
        sysconf.audit(_with_user(request, u), "parent_bind", f'{stn["name"]} ↔ {u["name"]}', "注册时绑定", school_id=stn["school_id"])
    tok = auth.issue_token(u)
    old_ck = request.cookies.get("hb_token", "").strip()
    if old_ck and old_ck != tok:
        db.run("DELETE FROM sessions WHERE token=?", old_ck)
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
    alert = u.get("login_alert") or ""
    if alert:
        try:
            a = __import__("json").loads(alert) if isinstance(alert, str) else alert
        except ValueError:
            a = None
        if a and a.get("tok") != _tok_hash(auth.token_of(request)):
            pub["login_alert"] = {"ip": a.get("ip"), "prev_ip": a.get("prev_ip"), "at": a.get("at")}
    tok = auth.token_of(request)
    sess = auth.session_of(tok)
    pub["remember"] = bool(sess and sess.get("remember"))
    pub["idle_minutes"] = auth.idle_limit(sess) // 60
    if u.get("school_id") and u["role"] in ("admin", "teacher", "student", "parent"):
        from .. import org
        pub["capabilities"] = org.capabilities(u["school_id"])
    resp = ok(pub)
    if tok and request.cookies.get("hb_token") != tok:
        auth.set_auth_cookie(resp, tok, request)
    return resp


@auth.require()
async def dismiss_login_alert(request: Request):
    db.update("users", "id=?", (me(request)["id"],), login_alert="")
    return ok()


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
    if b.get("new") == b.get("old"):
        raise ValueError("新密码不能和原密码相同")
    db.update("users", "id=?", (u["id"],), password_hash=auth.hash_password(b["new"]), token_version=u["token_version"] + 1,
              must_change_password=0)
    u = db.one("SELECT * FROM users WHERE id=?", u["id"])
    sysconf.audit(request, "password_change", u["login"])
    old = auth.session_of(auth.token_of(request))
    tok = auth.issue_token(u, bool(old and old.get("remember")))
    resp = ok({"token": tok})   # 其他设备上的登录失效
    auth.set_auth_cookie(resp, tok, request)
    return resp


@auth.require()
async def update_profile(request: Request):
    b = await body(request)
    u = me(request)
    fields = {}
    if str(b.get("name", "")).strip() and u["role"] != "student":   # 学生姓名以名单为准
        fields["name"] = str(b["name"]).strip()[:40]
    if "phone" in b:
        fields["phone"] = str(b["phone"]).strip()
    db.update("users", "id=?", (u["id"],), **fields)
    return ok(auth.public_user(db.one("SELECT * FROM users WHERE id=?", u["id"])))


routes = [
    Route("/api/config", config),
    Route("/api/auth/login", login, methods=["POST"]),
    Route("/api/auth/register", register, methods=["POST"]),
    Route("/api/auth/me", whoami),
    Route("/api/auth/logout", logout, methods=["POST"]), Route("/api/auth/login-alert/dismiss", dismiss_login_alert, methods=["POST"]),
    Route("/api/auth/password", change_password, methods=["POST"]),
    Route("/api/auth/profile", update_profile, methods=["PATCH"]),
]
