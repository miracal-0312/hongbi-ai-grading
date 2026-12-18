"""账号、登录会话、邀请码与权限检查。

身份：super（平台管理员）、admin（学校管理员）、teacher、student、parent。
所有接口都通过 @require(...) 声明允许的身份；涉及具体数据时，再用下面的 can_* 函数检查范围。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from functools import wraps

from starlette.requests import Request
from starlette.responses import JSONResponse

from . import campus, db, sysconf

log = logging.getLogger("hongbi.auth")

ROLES = {"super": "平台管理员", "admin": "学校管理员", "teacher": "教师", "student": "学生", "parent": "家长"}
DIVISIONS = ("小学", "初中", "高中")
STAFF_ROLES = {"principal": "校长", "division_head": "学部负责人", "grade_head": "年级负责人", "subject_lead": "备课组长"}
SESSION_DAYS = 14
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 去掉容易混淆的 0/O、1/I


# ---------------------------------------------------------------- 密码与邀请码
def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000)
    return f"pbkdf2$200000${salt}${dk.hex()}"


def check_password(pw: str, stored: str) -> bool:
    try:
        _, it, salt, h = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(it))
        return hmac.compare_digest(dk.hex(), h)
    except (ValueError, TypeError):
        return False


def new_code(n: int = 6, table: str = "", col: str = "") -> str:
    """生成邀请码；给出表名和列名时保证唯一。"""
    while True:
        code = "".join(secrets.choice(_ALPHABET) for _ in range(n))
        if not table or not db.one(f"SELECT 1 AS x FROM {table} WHERE {col}=?", code):
            return code


def validate_password(pw: str) -> None:
    if not isinstance(pw, str) or len(pw) < 6:
        raise ValueError("密码至少 6 位")


def validate_login(login: str) -> str:
    login = str(login or "").strip()
    if not (3 <= len(login) <= 32) or any(c.isspace() for c in login):
        raise ValueError("登录名需要 3–32 个字符，不能有空格")
    if db.one("SELECT id FROM users WHERE login=?", login):
        raise ValueError("这个登录名已被使用")
    return login


def create_user(role: str, login: str, password: str, name: str, school_id: int | None = None, phone: str = "",
                can_teach: bool | None = None, auto_principal: bool = True) -> int:
    validate_password(password)
    login = validate_login(login)
    name = str(name or "")
    if not name.strip():
        raise ValueError("请填写姓名")
    teach_flag = 1 if (can_teach if can_teach is not None else role == "teacher") else 0
    uid = db.insert("users", role=role, login=login, password_hash=hash_password(password), name=name.strip(),
                    school_id=school_id, phone=phone, can_teach=teach_flag, created_at=db.now())
    if role == "admin" and school_id and auto_principal:
        db.insert("staff_roles", school_id=school_id, user_id=uid, role_type="principal",
                  division="", grade="", subject="", created_at=db.now())
        from . import people
        people.record_roles(school_id, uid, set(), None)   # 职务任期履历：开通学校时的校长
    return uid


def ensure_super_admin() -> None:
    """首次启动时创建平台管理员。账号密码来自环境变量；未设置密码时随机生成并打印到日志。"""
    if db.one("SELECT id FROM users WHERE role='super'"):
        return
    login = os.getenv("SUPER_ADMIN_LOGIN", "admin")
    pw = os.getenv("SUPER_ADMIN_PASSWORD", "")
    generated = not pw
    if generated:
        pw = secrets.token_urlsafe(9)
    db.insert("users", role="super", login=login, password_hash=hash_password(pw), name="平台管理员", created_at=db.now())
    if generated:
        log.warning("=" * 60)
        log.warning("已创建平台管理员：登录名 %s，初始密码 %s（请登录后立即修改）", login, pw)
        log.warning("=" * 60)


# ---------------------------------------------------------------- 会话
def login(login_name: str, password: str, remember: bool = False, otp: str | None = None) -> tuple[str, dict]:
    u = db.one("SELECT * FROM users WHERE login=?", (login_name or "").strip())
    if not u or not check_password(password or "", u["password_hash"]):
        raise PermissionError("登录名或密码不正确")
    if u["status"] != "active":
        raise PermissionError("账号已停用，请联系学校管理员")
    if student_withdrawn(u):
        raise PermissionError("学籍状态为退学，学生账号已停用。如有疑问请联系班主任")
    if student_archived(u):
        raise PermissionError("学籍已归档，学生账号已停用。如需取回个人数据请联系学校")
    if u["school_id"]:
        sch = db.one("SELECT status FROM schools WHERE id=?", u["school_id"])
        if sch and sch["status"] != "active":
            raise PermissionError("所在学校已停用")
    from . import mfa
    mfa.check(u, otp)                    # v1.1 T17：已开启二次验证的账号需要动态码
    return issue_token(u, remember), public_user(u)


TEMP_SESSION_HOURS = 12   # 未勾选“保持登录”的会话最长有效期（即使一直在用、浏览器一直不关）
TOUCH_INTERVAL = 60       # 最后操作时间最多每 60 秒写一次库


def issue_token(u: dict, remember: bool = False) -> str:
    """remember=False（默认）：关闭浏览器即退出，闲置超时自动退出；remember=True：保持登录 session_days 天。"""
    tok = secrets.token_urlsafe(32)
    now = db.now()
    remember = bool(remember) and bool(sysconf.system().get("allow_remember", True))
    life = int(sysconf.system().get("session_days") or SESSION_DAYS) * 86400 if remember else TEMP_SESSION_HOURS * 3600
    db.insert("sessions", token=tok, user_id=u["id"], token_version=u["token_version"], created_at=now,
              expires_at=now + life, last_seen=now, remember=1 if remember else 0)
    return tok


def session_of(tok: str) -> dict | None:
    return db.one("SELECT * FROM sessions WHERE token=?", tok) if tok else None


def idle_limit(sess: dict | None) -> int:
    """会话的闲置自动退出时间（秒），0 表示不限。"""
    if sess and sess.get("remember"):
        return 0
    return int(sysconf.system().get("idle_minutes") or 0) * 60


def user_from_token(tok: str, touch: bool = True) -> dict | None:
    """touch=False 用于后台自动刷新（轮询批改进度等），不算作用户操作，不会推迟闲置退出。"""
    if not tok:
        return None
    s = db.one("SELECT * FROM sessions WHERE token=?", tok)
    now = db.now()
    if not s or s["expires_at"] < now:
        return None
    limit = idle_limit(s)
    last = s.get("last_seen") or s.get("created_at") or now
    if limit and now - last > limit:
        db.run("DELETE FROM sessions WHERE token=?", tok)
        return None
    if touch and now - last > TOUCH_INTERVAL:
        db.run("UPDATE sessions SET last_seen=? WHERE token=?", now, tok)
    u = db.one("SELECT * FROM users WHERE id=?", s["user_id"])
    if not u or u["status"] != "active" or u["token_version"] != s["token_version"]:
        return None
    if student_withdrawn(u):   # 班主任把学生改为退学后，已登录的会话立即失效
        return None
    if student_archived(u):    # 毕业满一年或手动归档后，已登录的会话立即失效
        return None
    if u["school_id"]:   # 学校被平台停用后，已登录的会话也立即失效
        sch = db.one("SELECT status FROM schools WHERE id=?", u["school_id"])
        if sch and sch["status"] != "active":
            return None
    return u


def student_withdrawn(u: dict) -> bool:
    if u.get("role") != "student":
        return False
    st = db.one("SELECT enroll_status FROM students WHERE user_id=?", u["id"])
    return bool(st and st.get("enroll_status") == "withdrawn")


def student_archived(u: dict) -> bool:
    if u.get("role") != "student":
        return False
    st = db.one("SELECT archived_at FROM students WHERE user_id=?", u["id"])
    return bool(st and (st.get("archived_at") or 0))


def token_of(request: Request) -> str:
    h = request.headers.get("authorization", "")
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    x = request.headers.get("x-token", "").strip()
    if x:
        return x
    # 会话只放在 HttpOnly Cookie 里（前端 JS 读不到，XSS 无法窃取）；
    # 跨站写请求由 main.SecurityMiddleware 校验 Origin / Referer / Sec-Fetch-Site 拦截。
    ck = request.cookies.get("hb_token", "").strip()
    if ck:
        return ck
    return ""


def _cookie_secure(request: Request | None = None) -> bool:
    flag = os.getenv("COOKIE_SECURE", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    if flag in ("0", "false", "no", "off"):
        return False
    if request is not None:
        if request.url.scheme == "https":
            return True
        if sysconf.is_trusted_proxy(request) and request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https":
            return True
    return False


def set_auth_cookie(resp, token: str, request: Request | None = None) -> None:
    """默认是会话级 Cookie，关闭浏览器即失效；勾选“保持登录”时保持到登录有效期结束。"""
    s = session_of(token)
    kw = {}
    if s and s.get("remember"):
        kw["max_age"] = int(sysconf.system().get("session_days") or SESSION_DAYS) * 86400
    resp.set_cookie(
        "hb_token", token, httponly=True, secure=_cookie_secure(request), samesite="lax", path="/", **kw,
    )


def clear_auth_cookie(resp) -> None:
    resp.delete_cookie("hb_token", path="/")


def public_user(u: dict) -> dict:
    out = {"id": u["id"], "role": u["role"], "role_name": ROLES[u["role"]], "login": u["login"], "name": u["name"],
           "phone": u.get("phone", ""), "school_id": u["school_id"], "must_change_password": bool(u.get("must_change_password"))}
    from . import mfa
    out["mfa_enabled"] = bool(u.get("totp_enabled"))
    out["mfa_setup_required"] = mfa.setup_pending(u)
    if u["school_id"]:
        sch = db.one("SELECT name FROM schools WHERE id=?", u["school_id"])
        out["school_name"] = sch["name"] if sch else ""
    if u["role"] in ("admin", "teacher"):
        cap = staff_capabilities(u)
        out.update(
            staff_roles=cap["roles"],
            admin_level=cap["admin_level"],
            has_school_panel=cap["has_school_panel"],
            can_manage_school=cap["can_manage_school"],
            can_manage_classes=cap["can_manage_classes"],
            manage_divisions=sorted(cap["manage_divisions"]),
            can_teach=cap["can_teach"],
        )
        if cap["admin_level"]:
            out["role_name"] = STAFF_ROLES.get(cap["admin_level"], out["role_name"])
    if u["role"] == "student":
        st = db.one("SELECT s.*, c.name AS class_name FROM students s LEFT JOIN classes c ON c.id=s.class_id WHERE s.user_id=?", u["id"])
        if st:
            out.update(student_id=st["id"], student_no=st["student_no"], class_name=st["class_name"] or "", bind_code=st["bind_code"])
    return out


class ConflictError(Exception):
    """乐观锁版本冲突 / 幂等键冲突 / 状态冲突（HTTP 409）。"""

    def __init__(self, msg: str, extra: dict | None = None):
        super().__init__(msg)
        self.extra = extra or {}


def err(status: int, msg: str, code: str = "", **extra) -> JSONResponse:
    return JSONResponse({"detail": msg, **({"code": code} if code else {}), **extra}, status_code=status)


# 必须先修改密码的账号（管理员重置密码、批量导入的初始密码）只能调用这些接口
MUST_CHANGE_ALLOWED = ("/api/auth/me", "/api/auth/password", "/api/auth/logout", "/api/config")


def random_password(n: int = 8) -> str:
    return "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(n))


def _role_allowed(u: dict, roles: tuple[str, ...]) -> bool:
    if not roles or u["role"] in roles:
        return True
    if "admin" in roles and u["role"] == "teacher" and staff_capabilities(u)["has_school_panel"]:
        return True
    if "teacher" in roles and u["role"] == "admin" and not u.get("acting_super") and staff_capabilities(u)["can_teach"]:
        return True
    return False


def require(*roles: str):
    """接口装饰器：校验登录和身份，把当前用户放到 request.state.user。"""
    def deco(fn):
        @wraps(fn)
        async def wrapper(request: Request):
            u = user_from_token(token_of(request), touch=request.headers.get("x-background") != "1")
            if not u:
                return err(401, "请先登录")
            request.state.real_user = u
            if u.get("must_change_password") and request.url.path not in MUST_CHANGE_ALLOWED:
                return err(403, "为了账号安全，请先修改初始密码", code="must_change_password")
            if not u.get("totp_enabled") and request.url.path not in MUST_CHANGE_ALLOWED and not request.url.path.startswith("/api/account/2fa"):
                from . import mfa
                if mfa.setup_pending(u):         # v1.1 T17：平台管理员、校长须先绑定二次验证
                    return err(403, "为了账号安全，请先开启二次验证", code="mfa_setup_required")
            if not _role_allowed(u, roles):
                # 平台管理员拥有最高权限：带上 X-School 头即可以该校校长身份使用学校管理员的全部接口
                acting = acting_admin(u, request) if "admin" in roles else None
                if not acting:
                    return err(403, "没有权限")
                u = acting
            request.state.user = u
            try:
                return await fn(request)
            except PermissionError as e:
                return err(403, str(e) or "没有权限")
            except LookupError as e:
                return err(404, str(e) or "不存在")
            except ConflictError as e:
                return err(409, str(e) or "存在并发冲突，请刷新后重试", code="conflict", **e.extra)
            except ValueError as e:
                return err(400, str(e))
        return wrapper
    return deco


def acting_admin(u: dict, request: Request) -> dict | None:
    """平台管理员代管学校：返回一个以该校管理员身份行事的用户副本（id、姓名仍是平台管理员本人）。"""
    if u["role"] != "super":
        return None
    raw = request.headers.get("x-school") or request.query_params.get("school")
    try:
        sid = int(raw or 0)
    except ValueError:
        return None
    if not sid or not db.one("SELECT id FROM schools WHERE id=?", sid):
        return None
    return {**u, "role": "admin", "school_id": sid, "acting_super": True}


# ---------------------------------------------------------------- 数据范围（统一多岗位 RBAC）
def teacher_classes(user_id: int) -> list[dict]:
    return db.q("SELECT class_id, subject, is_head FROM class_teachers WHERE user_id=?", user_id)


def teacher_class_ids(user_id: int) -> list[int]:
    return [r["class_id"] for r in teacher_classes(user_id)]


def teacher_head_class_ids(user_id: int) -> list[int]:
    return [r["class_id"] for r in teacher_classes(user_id) if r.get("is_head")]


def parse_subjects(raw: str | None) -> set[str]:
    text = str(raw or "")
    for sep in ("，", "、", "/", ";", "；"):
        text = text.replace(sep, ",")
    return {p.strip() for p in text.split(",") if p.strip()}


def user_staff_roles(u: dict) -> list[dict]:
    if not u or not u.get("school_id"):
        return []
    if u.get("acting_super"):
        return [{"role_type": "principal", "division": "", "grade": "", "subject": ""}]
    rows = db.q(
        "SELECT id, role_type, division, grade, subject, division_id, grade_no FROM staff_roles WHERE user_id=? AND school_id=? ORDER BY id",
        u["id"], u["school_id"],
    )
    if not rows and u.get("role") == "admin":
        return [{"role_type": "principal", "division": "", "grade": "", "subject": ""}]
    return rows


def staff_capabilities(u: dict) -> dict:
    """统一计算教职工的校内管理层级与教学能力（支持一岗多责与负责人兼任教师）。"""
    roles = user_staff_roles(u) if u.get("role") in ("admin", "teacher") else []
    is_principal = bool(u.get("acting_super")) or any(r["role_type"] == "principal" for r in roles)
    manage_divisions = {r["division"] for r in roles if r["role_type"] == "division_head" and r.get("division")}
    grade_scopes = [(r.get("division") or "", r.get("grade") or "") for r in roles if r["role_type"] == "grade_head" and r.get("grade")]
    # v1.1 T5：按学部编号 + 数字年级匹配班级（旧数据没有编号时退回文字匹配）
    grade_scope_ids = [(r.get("division_id") or 0, r.get("grade_no") or 0, r.get("division") or "", r.get("grade") or "")
                       for r in roles if r["role_type"] == "grade_head" and (r.get("grade") or r.get("grade_no"))]
    subject_lead_scopes = [
        (r.get("division") or "", r.get("grade") or "", r.get("subject") or "")
        for r in roles if r["role_type"] == "subject_lead" and r.get("subject")
    ]
    admin_level = (
        "principal" if is_principal
        else "division_head" if manage_divisions
        else "grade_head" if grade_scopes
        else "subject_lead" if subject_lead_scopes
        else ""
    )
    can_teach = False if u.get("acting_super") else (
        u.get("role") == "teacher" or bool(u.get("can_teach"))
    )
    return {
        "roles": roles,
        "admin_level": admin_level,
        "is_principal": is_principal,
        "manage_divisions": manage_divisions,
        "grade_scopes": grade_scopes,
        "grade_scope_ids": grade_scope_ids,
        "subject_lead_scopes": subject_lead_scopes,
        "has_school_panel": bool(admin_level),
        "can_manage_school": is_principal,
        "can_manage_classes": is_principal or bool(manage_divisions),
        "can_teach": can_teach,
    }


def _in_grade_scope(c: dict, scope: tuple) -> bool:
    """班级是否在某个年级范围内：(division_id, grade_no, 学部文字, 年级文字)。"""
    did, gno, sdiv, sgr = scope
    if gno and c.get("grade_no"):
        return c["grade_no"] == gno and (not did or not c.get("division_id") or c["division_id"] == did)
    return _match_div_grade(c.get("division") or "", c.get("grade") or "", sdiv, sgr)


def _active_classes(school_id: int) -> list[dict]:
    return db.q("SELECT id, division, grade, division_id, grade_no FROM classes WHERE school_id=? AND COALESCE(archived,0)=0", school_id)


def grade_head_class_ids(u: dict) -> list[int]:
    """年级负责人负责的在读班级。"""
    cap = staff_capabilities(u)
    if not cap["grade_scope_ids"]:
        return []
    return sorted({c["id"] for c in _active_classes(u["school_id"]) if any(_in_grade_scope(c, sc) for sc in cap["grade_scope_ids"])})


def teacher_grade_class_ids(u: dict) -> list[int]:
    """v1.1 T5 “负责年级”：老师任教的任一在读班级所在年级的全部在读班级（全科只读），以及任教班级本身。"""
    if u.get("acting_super") or not u.get("school_id"):
        return []
    taught = db.q("""SELECT c.id, c.division_id, c.grade_no FROM class_teachers ct JOIN classes c ON c.id=ct.class_id
                     WHERE ct.user_id=? AND c.school_id=?""", u["id"], u["school_id"])
    out = {r["id"] for r in taught}
    keys = {(r["division_id"], r["grade_no"]) for r in taught if r["grade_no"]}
    if keys:
        for c in _active_classes(u["school_id"]):
            if c["grade_no"] and (c["division_id"], c["grade_no"]) in keys:
                out.add(c["id"])
    return sorted(out)


def student_manage_class_ids(u: dict) -> list[int] | None:
    """可以修改学生信息的班级：校长 None（全校）；学部负责人本学部；年级负责人本年级（v1.1 T5）。班主任走班级页接口。"""
    m = admin_manage_class_ids(u)
    if m is None:
        return None
    return sorted(set(m) | set(grade_head_class_ids(u)))


def _match_div_grade(c_div: str, c_grade: str, s_div: str, s_grade: str) -> bool:
    if s_div and c_div != s_div:
        return False
    if s_grade and c_grade != s_grade:
        return False
    return bool(s_div or s_grade)


def admin_manage_class_ids(u: dict) -> list[int] | None:
    """校内管理写权限覆盖的班级：校长返回 None（全校）；学部负责人返回本学部班级；年级负责人/备课组长返回 []。"""
    cap = staff_capabilities(u)
    if cap["is_principal"]:
        return None
    if not cap["manage_divisions"]:
        return []
    divs = sorted(cap["manage_divisions"])
    marks = ",".join("?" * len(divs))
    ids = [r["id"] for r in db.q(f"SELECT id FROM school_divisions WHERE school_id=? AND name IN ({marks})", u["school_id"], *divs)]
    cond = f"division_id IN ({','.join('?' * len(ids))})" if ids else "0"
    return [r["id"] for r in db.q(f"SELECT id FROM classes WHERE school_id=? AND ({cond} OR (division_id IS NULL AND division IN ({marks})))",
                                  u["school_id"], *ids, *divs)]


def admin_view_class_ids(u: dict) -> list[int] | None:
    """校内管理全科只读权限覆盖的班级（校长/学部负责人/年级负责人）：校长返回 None（全校）。"""
    cap = staff_capabilities(u)
    if cap["is_principal"]:
        return None
    if not cap["manage_divisions"] and not cap["grade_scope_ids"]:
        return []
    out = set(admin_manage_class_ids(u) or []) | set(grade_head_class_ids(u))
    return sorted(out)


def subject_lead_class_ids(u: dict, subject: str | None = None) -> list[int]:
    """备课组长覆盖的班级（按学部/年级与可选学科过滤）。"""
    cap = staff_capabilities(u)
    if not cap["subject_lead_scopes"]:
        return []
    rows = _active_classes(u["school_id"])
    sl = [(r.get("division_id") or 0, r.get("grade_no") or 0, r.get("division") or "", r.get("grade") or "", r.get("subject") or "")
          for r in cap["roles"] if r["role_type"] == "subject_lead" and r.get("subject")]
    out = []
    subj = (subject or "").strip()
    for c in rows:
        for did, gno, sd, sg, ss in sl:
            if not gno and not sg:      # 只指定了学部
                if not (c.get("division_id") == did if did and c.get("division_id") else (c.get("division") or "") == sd):
                    continue
            elif not _in_grade_scope(c, (did, gno, sd, sg)):
                continue
            if not subj or subj in parse_subjects(ss):
                out.append(c["id"])
                break
    return sorted(set(out))


def school_panel_class_ids(u: dict) -> list[int] | None:
    """学校管理面板可见的所有班级（校长返回 None；其余返回管理范围 ∪ 备课组长范围）。"""
    v = admin_view_class_ids(u)
    if v is None:
        return None
    return sorted(set(v) | set(subject_lead_class_ids(u)))


def is_class_manager(u: dict, class_id: int) -> bool:
    """是否有权管理该班学生名单与家长绑定码：校长、该班所在学部负责人、该班所在年级负责人（v1.1 T5）、或该班班主任。"""
    c = db.one("SELECT school_id, division, grade, division_id, grade_no, archived FROM classes WHERE id=?", class_id)
    if not c or c["school_id"] != u.get("school_id"):
        return False
    cap = staff_capabilities(u)
    if cap["is_principal"]:
        return True
    m = admin_manage_class_ids(u)
    if m and class_id in m:
        return True
    if cap["grade_scope_ids"] and not c.get("archived") and any(_in_grade_scope(c, sc) for sc in cap["grade_scope_ids"]):
        return True
    if not u.get("acting_super") and db.one("SELECT 1 AS x FROM class_teachers WHERE class_id=? AND user_id=? AND is_head=1", class_id, u["id"]):
        return True
    return False


def exam_visible_class_ids(u: dict, e: dict) -> list[int] | None:
    """计算当前用户在这场考试中可见的班级 ID 列表（管理范围 ∪ 备课组长 ∪ 班主任 ∪ 科任）。

    返回 None 表示不按班级限制（校长、或考试创建人）；
    返回非空列表表示只读且仅限这些班级的学生数据；
    返回空列表表示无权查看这场考试。
    """
    if e["school_id"] != u.get("school_id") or u.get("role") not in ("admin", "teacher"):
        return []
    cap = staff_capabilities(u)
    if cap["is_principal"]:
        return None
    e_cids = set(e.get("class_ids") or [])
    e_subj = (e.get("subject") or "").strip()
    allowed: set[int] = set()
    if not u.get("acting_super") and e["owner_id"] == u["id"]:
        ex = owner_excluded_ids(e)
        if not ex:
            return None
        allowed.update(e_cids - ex)   # 出卷人已调离的班级：权限留在岗位上，不再可见
    # 1. 学部负责人 / 年级负责人：管辖班级全科可见
    v = admin_view_class_ids(u)
    if v:
        allowed.update(e_cids & set(v))
    # 2. 备课组长：管辖学部/年级内对应学科可见
    if e_subj and cap["subject_lead_scopes"]:
        allowed.update(e_cids & set(subject_lead_class_ids(u, e_subj)))
    # 3. 教学身份（v1.1 T5）：负责年级内的全部班级、全部学科只读可见；受邀协同阅卷教师可见所分配班级
    if not u.get("acting_super"):
        allowed.update(e_cids & set(teacher_grade_class_ids(u)))
        # 受邀协同阅卷：盲评考试不因协批身份获得查看学生身份的权限，只能通过“按题复核”匿名批改（H2）
        if campus.is_exam_grader(u, e) and not e.get("blind_review"):
            _, g_cids = campus.grader_filter(u, e)
            if g_cids is None:
                return None
            allowed.update(e_cids & g_cids)
    return sorted(allowed)


def check_exam_for_grading(u: dict, exam_id: int) -> dict:
    """按题复核、改分、处理申诉：出卷人、受邀协批老师（含盲评）或有查看权限的人可以进入，具体能否改分另行判断。"""
    e = db.one("SELECT * FROM exams WHERE id=?", exam_id)
    if not e:
        raise LookupError("考试不存在")
    _tag_exam(e)
    if campus.is_exam_grader(u, e):
        return e
    return check_exam(u, exam_id)


def is_subject_lead_for(u: dict, e: dict) -> bool:
    """这场考试学科、班级范围内的学科组长（备课组长）：只有他们可以重新分配已分配的阅卷任务（2026-12-08 规则）。"""
    if not u or not e or u.get("acting_super") or u.get("school_id") != e.get("school_id"):
        return False
    subj = (e.get("subject") or "").strip()
    cids = {int(c) for c in (e.get("class_ids") or []) if c}
    if not subj or not cids:
        return False
    return cids <= set(subject_lead_class_ids(u, subj))


def check_reassign(u: dict, exam_id: int) -> dict:
    e = db.one("SELECT * FROM exams WHERE id=?", exam_id)
    if not e:
        raise LookupError("考试不存在")
    _tag_exam(e)
    if not is_subject_lead_for(u, e):
        raise PermissionError("答卷已经分配过，只有本学科的学科组长可以重新分配")
    return e


def can_assign_grading(u: dict, e: dict) -> bool:
    """能否安排这场考试的阅卷任务：出卷人；校长；负责该学部的学部负责人；考试班级都在本年级的年级主任。"""
    if not u or not e or u.get("acting_super") or u.get("school_id") != e.get("school_id"):
        return False
    if e.get("owner_id") == u["id"] and staff_capabilities(u)["can_teach"]:
        return True
    if u.get("role") not in ("teacher", "admin"):
        return False
    if is_subject_lead_for(u, e):
        return True
    allowed = admin_manage_class_ids(u)
    if allowed is None:
        return True
    cids = {int(c) for c in (e.get("class_ids") or []) if c}
    if not cids:
        return False
    return cids <= (set(allowed) | set(grade_head_class_ids(u)))


def check_assign(u: dict, exam_id: int) -> dict:
    e = db.one("SELECT * FROM exams WHERE id=?", exam_id)
    if not e:
        raise LookupError("考试不存在")
    _tag_exam(e)
    if not can_assign_grading(u, e):
        raise PermissionError("只有出卷人、校长、学部负责人或年级主任可以安排阅卷任务")
    return e


def log_division_scope(u: dict) -> list[int] | None:
    """操作日志、模型用量的查看范围（v1.1 T14）：校长 None（全部）；学部负责人为所负责学部的编号；其他人没有权限。"""
    cap = staff_capabilities(u)
    if cap["is_principal"]:
        return None
    from . import org
    ids = [d["id"] for d in (org.division_by_name(u["school_id"], n) for n in cap["manage_divisions"]) if d]
    if not ids:
        raise PermissionError("仅校长或学部负责人可以查看")
    return ids


def owner_excluded_ids(e: dict) -> set[int]:
    raw = e.get("owner_exclude") or []
    if isinstance(raw, str):
        import json as _j
        try:
            raw = _j.loads(raw or "[]")
        except ValueError:
            raw = []
    return {int(x) for x in raw}


def owner_blocked(u: dict, e: dict, student_id: int | None) -> bool:
    """出卷人对已调离班级学生的答卷不能再修改（交给该班新任课老师）。"""
    ex = owner_excluded_ids(e)
    if not ex or e.get("owner_id") != u.get("id") or not student_id:
        return False
    st = db.one("SELECT class_id FROM students WHERE id=?", student_id)
    return bool(st and st["class_id"] in ex)


def owner_excluded_sql(e: dict, col: str = "id") -> tuple[str, list]:
    """批量操作时排除出卷人已调离班级的答卷。"""
    ex = sorted(owner_excluded_ids(e))
    if not ex:
        return "", []
    return (f" AND {col} NOT IN (SELECT x.id FROM submissions x JOIN students st ON st.id=x.student_id "
            f"WHERE x.exam_id=? AND st.class_id IN ({','.join('?' * len(ex))}))"), [e["id"], *ex]


def student_profile_scope(u: dict, st: dict) -> dict:
    """计算查看学生学情档案时的数据过滤范围。"""
    if u["role"] in ("student", "parent"):
        return {"published_only": True, "subjects": None, "owner_id": None, "is_head": False, "scope_label": ""}
    cap = staff_capabilities(u)
    cid = st.get("class_id")
    if cap["is_principal"]:
        return {"published_only": False, "subjects": None, "owner_id": None, "is_head": True, "scope_label": "校长视角 · 全科数据"}
    v = admin_view_class_ids(u)
    if v is not None and cid in v:
        lbl = "学部负责人视角 · 全科数据" if cap["manage_divisions"] else "年级负责人视角 · 全科数据"
        return {"published_only": False, "subjects": None, "owner_id": None, "is_head": True, "scope_label": lbl}
    ct = db.one("SELECT subject, is_head FROM class_teachers WHERE class_id=? AND user_id=?", cid, u["id"]) if not u.get("acting_super") else None
    if ct and ct.get("is_head"):
        return {"published_only": False, "subjects": None, "owner_id": None, "is_head": True, "scope_label": "班主任视角 · 全科数据"}
    if cid and cid in teacher_grade_class_ids(u):      # v1.1 T5：负责年级内全科只读
        return {"published_only": False, "subjects": None, "owner_id": None, "is_head": False,
                "scope_label": ("任课老师视角" if ct else "同年级老师视角") + " · 全科数据（只读）"}
    subjs: set[str] = set()
    if ct:
        subjs.update(parse_subjects(ct.get("subject")))
    if cid and cap["subject_lead_scopes"]:
        c = db.one("SELECT division, grade FROM classes WHERE id=?", cid)
        if c:
            for sd, sg, ss in cap["subject_lead_scopes"]:
                if _match_div_grade(c.get("division") or "", c.get("grade") or "", sd, sg):
                    subjs.update(parse_subjects(ss))
    return {"published_only": False, "subjects": subjs, "owner_id": u["id"], "is_head": False, "scope_label": ""}


def child_ids(parent_id: int) -> list[int]:
    """家长绑定的孩子；已归档的学生不再对家长可见（v1.1 T10）。"""
    return [r["student_id"] for r in db.q("SELECT pl.student_id FROM parent_links pl JOIN students s ON s.id=pl.student_id "
                                          "WHERE pl.parent_id=? AND COALESCE(s.archived_at,0)=0", parent_id)]


def student_id_of(user_id: int) -> int | None:
    s = db.one("SELECT id FROM students WHERE user_id=?", user_id)
    return s["id"] if s else None


def tag_division(division_id) -> None:
    """v1.1 T14：记下本次请求操作对象所属的学部，操作日志和模型用量按学部归属。"""
    from . import sysconf
    from .ai import gateway as gw
    sysconf.audit_division.set(division_id)
    gw.current_division.set(division_id)


def _tag_exam(e: dict) -> None:
    from . import org
    tag_division(org.division_id_of_classes(e.get("class_ids") if isinstance(e.get("class_ids"), list) else []))


def check_exam(u: dict, exam_id: int, write: bool = False) -> dict:
    """出卷人可读写；校长、学部/年级负责人、备课组长、班主任与同科老师在各自权限范围内只读。"""
    e = db.one("SELECT * FROM exams WHERE id=?", exam_id)
    if not e:
        raise LookupError("考试不存在")
    _tag_exam(e)
    if u.get("role") in ("teacher", "admin") and e["school_id"] == u.get("school_id"):
        if not u.get("acting_super") and e["owner_id"] == u["id"] and staff_capabilities(u)["can_teach"]:
            return e
        if not write:
            allowed = exam_visible_class_ids(u, e)
            if allowed is None or allowed:
                return e
    raise PermissionError("没有权限访问这场考试")


def check_class(u: dict, class_id: int, manage: bool = False) -> dict:
    c = db.one("SELECT * FROM classes WHERE id=?", class_id)
    if not c:
        raise LookupError("班级不存在")
    tag_division(c.get("division_id"))
    if c["school_id"] != u.get("school_id"):
        raise PermissionError("没有权限访问这个班级")
    if manage:
        if is_class_manager(u, class_id):
            return c
        raise PermissionError("只有校长、本学部负责人、本年级负责人或本班班主任可以管理该班级名单和绑定码")
    p_cids = school_panel_class_ids(u)
    if p_cids is None or class_id in p_cids:
        return c
    if class_id in teacher_grade_class_ids(u):          # 负责年级内的班级（只读）
        return c
    raise PermissionError("没有权限访问这个班级")


def school_active(school_id: int | None) -> bool:
    if not school_id:
        return True
    sch = db.one("SELECT status FROM schools WHERE id=?", school_id)
    return bool(sch and sch["status"] == "active")


def check_student(u: dict, student_id: int) -> dict:
    s = db.one("SELECT * FROM students WHERE id=?", student_id)
    if not s:
        raise LookupError("学生不存在")
    if s.get("class_id"):
        c_ = db.one("SELECT division_id FROM classes WHERE id=?", s["class_id"])
        tag_division(c_["division_id"] if c_ else None)
    r = u["role"]
    if r == "student" and s["user_id"] == u["id"]:
        return s
    if r == "parent" and student_id in child_ids(u["id"]):
        if not school_active(s["school_id"]):
            raise PermissionError("孩子所在学校已停用")
        return s
    if r in ("admin", "teacher") and s["school_id"] == u.get("school_id"):
        p_cids = school_panel_class_ids(u)
        if p_cids is None or s["class_id"] in p_cids:
            return s
        if s["class_id"] and s["class_id"] in teacher_grade_class_ids(u):   # 负责年级内的学生（只读）
            return s
    raise PermissionError("没有权限查看这名学生")


def check_submission_view(u: dict, sid: int) -> dict:
    """查看答卷：教职工按考试及可见班级权限；学生/家长只能看已发布的、属于自己或孩子的答卷。"""
    sub = db.one("SELECT * FROM submissions WHERE id=?", sid)
    if not sub:
        raise LookupError("答卷不存在")
    if u["role"] in ("teacher", "admin"):
        e = check_exam(u, sub["exam_id"])
        allowed = exam_visible_class_ids(u, e)
        if allowed is not None:
            cid = sub.get("class_id_snapshot")
            if not cid and sub["student_id"]:
                st = db.one("SELECT class_id FROM students WHERE id=?", sub["student_id"])
                cid = st["class_id"] if st else None
            if not cid or cid not in allowed:
                raise PermissionError("没有权限查看其他班级的答卷")
        return sub
    if u["role"] in ("student", "parent") and sub["published"] and sub["student_id"]:
        check_student(u, sub["student_id"])
        return sub
    raise PermissionError("没有权限查看这份答卷")


def _file_owner(rel: str) -> dict | None:
    """图片归属：优先查 file_refs 索引；旧数据没有登记时扫描一次并补登记。"""
    r = db.one("SELECT * FROM file_refs WHERE path=?", rel)
    if r:
        return r
    for sub in db.q("SELECT id, pages, raw FROM submissions WHERE pages LIKE ? OR raw LIKE ?", f"%{rel}%", f"%{rel}%"):
        if any(isinstance(p, dict) and p.get("image") == rel for p in (sub.get("pages") or [])):
            db.register_file(rel, "page", submission_id=sub["id"])
        elif rel in (sub.get("raw") or []):
            db.register_file(rel, "raw", submission_id=sub["id"])
        else:
            continue
        return db.one("SELECT * FROM file_refs WHERE path=?", rel)
    it = db.one("SELECT submission_id FROM items WHERE crop=?", rel)
    if it:
        db.register_file(rel, "crop", submission_id=it["submission_id"])
        return db.one("SELECT * FROM file_refs WHERE path=?", rel)
    tp = db.one("SELECT exam_id FROM template_pages WHERE image=?", rel)
    if tp:
        db.register_file(rel, "tpl", exam_id=tp["exam_id"])
        return db.one("SELECT * FROM file_refs WHERE path=?", rel)
    return None


def check_file_access(u: dict, rel: str) -> bool:
    """校验登录用户是否有权访问 /files/... 下的图片（C-1）。

    学生 / 家长只能看自己或孩子已发布答卷的对齐页（page），不能看原图（raw）、切题小图和试卷模板；
    教职工按考试和可见班级权限；平台管理员可以看全部。
    """
    rel = str(rel or "").lstrip("/")
    if not rel.startswith("files/") or rel.startswith("files/exports/"):
        return False
    if u["role"] == "super":
        return True
    own = _file_owner(rel)
    if not own:
        return False
    try:
        if own["kind"] in ("page", "raw", "crop") and own.get("submission_id"):
            if own["kind"] != "page" and u["role"] in ("student", "parent"):
                return False
            if own["kind"] == "crop" and u["role"] in ("teacher", "admin"):
                # 切题小图只含一道题的作答、不含姓名：受邀协批老师（含盲评）只能看自己被分配的题、班级与份数
                sub = db.one("SELECT id, exam_id, student_id, class_id_snapshot FROM submissions WHERE id=?", own["submission_id"])
                e = db.one("SELECT * FROM exams WHERE id=?", sub["exam_id"]) if sub else None
                if e and campus.is_exam_grader(u, e):
                    qnos, cids = campus.grader_filter(u, e)
                    it = db.one("SELECT qno FROM items WHERE crop=?", rel)
                    st = db.one("SELECT class_id FROM students WHERE id=?", sub["student_id"]) if sub.get("student_id") else None
                    eff_cid = sub.get("class_id_snapshot") or (st["class_id"] if st else None)
                    q_ok = qnos is None or (it and str(it["qno"]) in qnos)
                    c_ok = cids is None or (eff_cid in cids)
                    if q_ok and c_ok:
                        from . import gradework
                        mine = gradework.assigned_subs(e["id"], it["qno"], u["id"]) if it else None
                        if mine is None or sub["id"] in mine:
                            return True
            check_submission_view(u, own["submission_id"])
            return True
        if own["kind"] == "tpl" and own.get("exam_id") and u["role"] in ("teacher", "admin"):
            check_exam(u, own["exam_id"])
            return True
    except (PermissionError, LookupError):
        return False
    return False
