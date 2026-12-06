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

from . import db, sysconf

log = logging.getLogger("hongbi.auth")

ROLES = {"super": "平台管理员", "admin": "学校管理员", "teacher": "教师", "student": "学生", "parent": "家长"}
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
    if len(pw or "") < 6:
        raise ValueError("密码至少 6 位")


def validate_login(login: str) -> str:
    login = (login or "").strip()
    if not (3 <= len(login) <= 32) or any(c.isspace() for c in login):
        raise ValueError("登录名需要 3–32 个字符，不能有空格")
    if db.one("SELECT id FROM users WHERE login=?", login):
        raise ValueError("这个登录名已被使用")
    return login


def create_user(role: str, login: str, password: str, name: str, school_id: int | None = None, phone: str = "") -> int:
    validate_password(password)
    login = validate_login(login)
    if not (name or "").strip():
        raise ValueError("请填写姓名")
    return db.insert("users", role=role, login=login, password_hash=hash_password(password), name=name.strip(),
                     school_id=school_id, phone=phone, created_at=db.now())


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
def login(login_name: str, password: str) -> tuple[str, dict]:
    u = db.one("SELECT * FROM users WHERE login=?", (login_name or "").strip())
    if not u or not check_password(password or "", u["password_hash"]):
        raise PermissionError("登录名或密码不正确")
    if u["status"] != "active":
        raise PermissionError("账号已停用，请联系学校管理员")
    if u["school_id"]:
        sch = db.one("SELECT status FROM schools WHERE id=?", u["school_id"])
        if sch and sch["status"] != "active":
            raise PermissionError("所在学校已停用")
    return issue_token(u), public_user(u)


def issue_token(u: dict) -> str:
    tok = secrets.token_urlsafe(32)
    db.insert("sessions", token=tok, user_id=u["id"], token_version=u["token_version"], created_at=db.now(),
              expires_at=db.now() + int(sysconf.system().get("session_days") or SESSION_DAYS) * 86400)
    return tok


def user_from_token(tok: str) -> dict | None:
    if not tok:
        return None
    s = db.one("SELECT * FROM sessions WHERE token=?", tok)
    if not s or s["expires_at"] < db.now():
        return None
    u = db.one("SELECT * FROM users WHERE id=?", s["user_id"])
    if not u or u["status"] != "active" or u["token_version"] != s["token_version"]:
        return None
    if u["school_id"]:   # 学校被平台停用后，已登录的会话也立即失效
        sch = db.one("SELECT status FROM schools WHERE id=?", u["school_id"])
        if sch and sch["status"] != "active":
            return None
    return u


def token_of(request: Request) -> str:
    h = request.headers.get("authorization", "")
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return request.headers.get("x-token", "") or request.query_params.get("token", "")


def public_user(u: dict) -> dict:
    out = {"id": u["id"], "role": u["role"], "role_name": ROLES[u["role"]], "login": u["login"], "name": u["name"],
           "phone": u.get("phone", ""), "school_id": u["school_id"]}
    if u["school_id"]:
        sch = db.one("SELECT name FROM schools WHERE id=?", u["school_id"])
        out["school_name"] = sch["name"] if sch else ""
    if u["role"] == "student":
        st = db.one("SELECT s.*, c.name AS class_name FROM students s LEFT JOIN classes c ON c.id=s.class_id WHERE s.user_id=?", u["id"])
        if st:
            out.update(student_id=st["id"], student_no=st["student_no"], class_name=st["class_name"] or "", bind_code=st["bind_code"])
    return out


def err(status: int, msg: str) -> JSONResponse:
    return JSONResponse({"detail": msg}, status_code=status)


def require(*roles: str):
    """接口装饰器：校验登录和身份，把当前用户放到 request.state.user。"""
    def deco(fn):
        @wraps(fn)
        async def wrapper(request: Request):
            u = user_from_token(token_of(request))
            if not u:
                return err(401, "请先登录")
            request.state.real_user = u
            if roles and u["role"] not in roles:
                # 平台管理员拥有最高权限：带上 X-School 头即可以该校管理员的身份使用学校管理员的所有接口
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


# ---------------------------------------------------------------- 数据范围
def teacher_class_ids(user_id: int) -> list[int]:
    return [r["class_id"] for r in db.q("SELECT class_id FROM class_teachers WHERE user_id=?", user_id)]


def child_ids(parent_id: int) -> list[int]:
    return [r["student_id"] for r in db.q("SELECT student_id FROM parent_links WHERE parent_id=?", parent_id)]


def student_id_of(user_id: int) -> int | None:
    s = db.one("SELECT id FROM students WHERE user_id=?", user_id)
    return s["id"] if s else None


def check_exam(u: dict, exam_id: int, write: bool = False) -> dict:
    """教师：只能操作自己创建的考试，或适用班级里有自己任教班级的考试（只读）；学校管理员：本校考试只读。"""
    e = db.one("SELECT * FROM exams WHERE id=?", exam_id)
    if not e:
        raise LookupError("考试不存在")
    if u["role"] == "teacher" and e["school_id"] == u["school_id"]:
        if e["owner_id"] == u["id"]:
            return e
        if not write and set(e["class_ids"] or []) & set(teacher_class_ids(u["id"])):
            return e
    if u["role"] == "admin" and e["school_id"] == u["school_id"] and not write:
        return e
    raise PermissionError("没有权限访问这场考试")


def check_class(u: dict, class_id: int) -> dict:
    c = db.one("SELECT * FROM classes WHERE id=?", class_id)
    if not c:
        raise LookupError("班级不存在")
    if u["role"] == "admin" and c["school_id"] == u["school_id"]:
        return c
    if u["role"] == "teacher" and class_id in teacher_class_ids(u["id"]):
        return c
    raise PermissionError("没有权限访问这个班级")


def check_student(u: dict, student_id: int) -> dict:
    s = db.one("SELECT * FROM students WHERE id=?", student_id)
    if not s:
        raise LookupError("学生不存在")
    r = u["role"]
    if r == "admin" and s["school_id"] == u["school_id"]:
        return s
    if r == "teacher" and s["class_id"] in teacher_class_ids(u["id"]):
        return s
    if r == "student" and s["user_id"] == u["id"]:
        return s
    if r == "parent" and student_id in child_ids(u["id"]):
        return s
    raise PermissionError("没有权限查看这名学生")


def check_submission_view(u: dict, sid: int) -> dict:
    """查看答卷：教师/管理员按考试权限；学生/家长只能看已发布的、属于自己或孩子的答卷。"""
    sub = db.one("SELECT * FROM submissions WHERE id=?", sid)
    if not sub:
        raise LookupError("答卷不存在")
    if u["role"] in ("teacher", "admin"):
        check_exam(u, sub["exam_id"])
        return sub
    if u["role"] in ("student", "parent") and sub["published"] and sub["student_id"]:
        check_student(u, sub["student_id"])
        return sub
    raise PermissionError("没有权限查看这份答卷")
