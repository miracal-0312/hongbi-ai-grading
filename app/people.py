"""学生证件与各角色字段（v1.1 T4 / T16）。

- 学生证件号：加密保存（`id_no_enc`），用带服务器密钥的哈希查重（`id_no_hmac`），页面只显示后 4 位。
  完整号码只有班主任及以上可以查看，每次查看、导出都写操作日志；证件号从不发送给 AI 模型，也不写进日志明文。
- 届别 `cohort`：预计从当前学部毕业的年份。按班级年级和学制推算，留级、复读时可以手工调整，毕业归档按它判断。
- 家长绑定：主联系人（每个学生最多一位）、绑定方式、代绑操作人。
- 职务任期履历 `staff_role_history`：任命、撤销职务、办理离职时自动写入。
"""
from __future__ import annotations

import re
import time

from . import db

ID_TYPES = {"id_card": "居民身份证", "passport": "护照", "hk_mo_tw": "港澳台居民证件", "other": "其他证件"}
CATEGORIES = {"regular": "普通", "guest": "借读", "repeat": "复读", "art_sport": "艺体"}
BIND_METHODS = {"code": "绑定码", "register": "注册时绑定", "staff": "老师代绑"}

_W = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CHECK = "10X98765432"


# ---------------------------------------------------------------- 证件号
def normalize_id(id_type: str | None, raw: str | None) -> tuple[str, str]:
    """校验并规范证件号，返回 (证件类型, 规范号码)；号码为空返回 (类型, "")。"""
    t = str(id_type or "id_card").strip() or "id_card"
    if t not in ID_TYPES:
        raise ValueError("证件类型只能是：" + " / ".join(ID_TYPES.values()))
    v = re.sub(r"[\s\-]", "", str(raw or "")).upper()
    if not v:
        return t, ""
    if t == "id_card":
        if not re.fullmatch(r"\d{17}[\dX]", v):
            raise ValueError("居民身份证号应为 18 位（最后一位可以是 X）")
        if _CHECK[sum(int(a) * w for a, w in zip(v[:17], _W)) % 11] != v[17]:
            raise ValueError("居民身份证号校验位不正确，请核对")
    elif t == "passport":
        if not re.fullmatch(r"[A-Z0-9]{5,20}", v):
            raise ValueError("护照号应为 5～20 位字母或数字")
    elif t == "hk_mo_tw":
        v = v.replace("（", "(").replace("）", ")")
        if not re.fullmatch(r"[A-Z0-9()]{6,20}", v):
            raise ValueError("港澳台居民证件号应为 6～20 位字母或数字")
    elif not re.fullmatch(r"[A-Z0-9()]{4,30}", v):
        raise ValueError("证件号应为 4～30 位字母或数字")
    return t, v


def id_hash(id_type: str, norm: str) -> str:
    from .sysconf import keyed_hash
    return keyed_hash("student-id", f"{id_type}:{norm}") if norm else ""


def id_fields(school_id: int, id_type: str | None, raw: str | None, exclude_student: int | None = None) -> dict:
    """写入 students 的证件字段；证件号已被本校其他档案使用时报错并指出是哪份档案。raw 为空表示清空证件号。"""
    from .sysconf import encrypt
    t, v = normalize_id(id_type, raw)
    if not v:
        return {"id_type": t, "id_no_enc": "", "id_no_hmac": "", "id_no_last4": ""}
    h = id_hash(t, v)
    dup = db.one("""SELECT s.id, s.name, s.student_no, c.name AS class_name FROM students s LEFT JOIN classes c ON c.id=s.class_id
                    WHERE s.school_id=? AND s.id_type=? AND s.id_no_hmac=? AND s.id!=?""", school_id, t, h, exclude_student or 0)
    if dup:
        raise ValueError(f"该证件已有档案：{dup['name']}（学号 {dup['student_no']}"
                         + (f"，{dup['class_name']}" if dup.get("class_name") else "") + "），不要重复建档；如需转班请在原档案上操作")
    return {"id_type": t, "id_no_enc": encrypt(v), "id_no_hmac": h, "id_no_last4": v[-4:]}


def masked(st: dict) -> str:
    return f"****{st['id_no_last4']}" if st.get("id_no_last4") else ""


def reveal(st: dict) -> str:
    from .sysconf import decrypt
    return decrypt(st.get("id_no_enc") or "")


def public_id(st: dict, can_see: bool) -> dict:
    """列表里的证件信息：有权限（班主任及以上）时给证件类型和后 4 位，否则只告诉“是否已登记”。"""
    has = bool(st.get("id_no_last4"))
    if not can_see:
        return {"has_id_no": has}
    return {"has_id_no": has, "id_type": st.get("id_type") or "id_card", "id_masked": masked(st)}


# ---------------------------------------------------------------- 届别
def school_year_end(ts: float | None = None) -> int:
    """当前学年结束的年份：8 月起算新学年（2026 年 9 月 → 2027）。"""
    t = time.localtime(ts or time.time())
    return t.tm_year + 1 if t.tm_mon >= 8 else t.tm_year


def cohort_of_class(c: dict) -> int:
    """班级届别：预计从当前学部毕业的年份。没有数字年级的班级返回 0。"""
    from . import org
    g = int(c.get("grade_no") or 0)
    if not g or not c.get("school_id"):
        return 0
    d = org.division_of_grade(c["school_id"], g)
    if not d:
        return 0
    return school_year_end() + (d["grade_max"] - g)


def check_cohort(v) -> int:
    try:
        n = int(v or 0)
    except (TypeError, ValueError):
        raise ValueError("届别应为年份，如 2027")
    if n and not 2000 <= n <= 2100:
        raise ValueError("届别应为年份，如 2027")
    return n


def new_student_fields(school_id: int, class_row: dict | None, b: dict | None = None, exclude_student: int | None = None) -> dict:
    """新建 / 导入学生时的证件、届别、类别、入学年份字段。"""
    b = b or {}
    out = {"cohort": check_cohort(b.get("cohort")) or (cohort_of_class(class_row) if class_row else 0),
           "entry_year": int(b.get("entry_year") or time.localtime().tm_year)}
    cat = str(b.get("category") or "regular")
    if cat not in CATEGORIES:
        raise ValueError("学生类别只能是：" + " / ".join(CATEGORIES.values()))
    out["category"] = cat
    if str(b.get("id_no") or "").strip():
        out.update(id_fields(school_id, b.get("id_type"), b.get("id_no"), exclude_student))
    return out


# ---------------------------------------------------------------- 家长绑定
def link_parent(parent_id: int, student_id: int, relation: str, method: str, bound_by: int | None = None) -> None:
    first = not db.one("SELECT 1 AS x FROM parent_links WHERE student_id=?", student_id)
    db.insert("parent_links", parent_id=parent_id, student_id=student_id, relation=(relation or "家长")[:10], created_at=db.now(),
              is_primary=1 if first else 0, bind_method=method if method in BIND_METHODS else "code", bound_by=bound_by)


def unlink_parent(parent_id: int, student_id: int) -> None:
    row = db.one("SELECT is_primary FROM parent_links WHERE parent_id=? AND student_id=?", parent_id, student_id)
    db.run("DELETE FROM parent_links WHERE parent_id=? AND student_id=?", parent_id, student_id)
    if row and row["is_primary"]:
        nxt = db.one("SELECT parent_id FROM parent_links WHERE student_id=? ORDER BY created_at, parent_id LIMIT 1", student_id)
        if nxt:
            db.run("UPDATE parent_links SET is_primary=1 WHERE parent_id=? AND student_id=?", nxt["parent_id"], student_id)


def set_primary(student_id: int, parent_id: int) -> None:
    if not db.one("SELECT 1 AS x FROM parent_links WHERE parent_id=? AND student_id=?", parent_id, student_id):
        raise LookupError("该家长没有绑定这个学生")
    with db.tx():
        db.run("UPDATE parent_links SET is_primary=0 WHERE student_id=?", student_id)
        db.run("UPDATE parent_links SET is_primary=1 WHERE parent_id=? AND student_id=?", parent_id, student_id)


# ---------------------------------------------------------------- 职务任期履历
def _key(r) -> tuple:
    return (r["role_type"], r.get("division") or "", r.get("grade") or "", r.get("subject") or "")


def roles_snapshot(school_id: int, user_id: int) -> set:
    return {_key(r) for r in db.q("SELECT * FROM staff_roles WHERE school_id=? AND user_id=?", school_id, user_id)}


def record_roles(school_id: int, user_id: int, before: set, actor: int | None, reason: str = "") -> list[str]:
    """对比职务变化：新增的写入任期开始，撤销的补上任期结束。返回变化说明。"""
    from .auth import STAFF_ROLES
    after = roles_snapshot(school_id, user_id)
    now = db.now()
    notes = []
    for k in before - after:
        db.run("""UPDATE staff_role_history SET end_ts=?, ended_by=?, end_reason=? WHERE school_id=? AND user_id=? AND role_type=?
                  AND division=? AND grade=? AND subject=? AND end_ts=0""", now, actor, reason[:60] or "撤销职务", school_id, user_id, *k)
        notes.append(f"卸任{STAFF_ROLES.get(k[0], k[0])}")
    for k in after - before:
        db.insert("staff_role_history", school_id=school_id, user_id=user_id, role_type=k[0], division=k[1], grade=k[2], subject=k[3],
                  start_ts=now, end_ts=0, appointed_by=actor, created_at=now)
        notes.append(f"任命{STAFF_ROLES.get(k[0], k[0])}")
    return notes


def role_history(school_id: int, user_id: int | None = None, role_type: str | None = None) -> list[dict]:
    conds, args = ["h.school_id=?"], [school_id]
    if user_id:
        conds.append("h.user_id=?")
        args.append(user_id)
    if role_type:
        conds.append("h.role_type=?")
        args.append(role_type)
    return db.q(f"""SELECT h.*, u.name AS user_name, a.name AS appointed_by_name, e.name AS ended_by_name FROM staff_role_history h
                    LEFT JOIN users u ON u.id=h.user_id LEFT JOIN users a ON a.id=h.appointed_by LEFT JOIN users e ON e.id=h.ended_by
                    WHERE {' AND '.join(conds)} ORDER BY h.start_ts DESC, h.id DESC""", *args)


# ---------------------------------------------------------------- 迁移
def migrate(conn) -> None:
    def cols(t):
        return {r["name"] for r in conn.execute(f"PRAGMA table_info({t})")}

    specs = {
        "students": (("id_type", "TEXT DEFAULT 'id_card'"), ("id_no_enc", "TEXT DEFAULT ''"), ("id_no_hmac", "TEXT DEFAULT ''"),
                     ("id_no_last4", "TEXT DEFAULT ''"), ("entry_year", "INTEGER DEFAULT 0"), ("cohort", "INTEGER DEFAULT 0"),
                     ("category", "TEXT DEFAULT 'regular'"), ("withdrawn_at", "REAL DEFAULT 0"), ("former_nos", "TEXT DEFAULT '[]'"),
                     ("graduated_at", "REAL DEFAULT 0"), ("archived_at", "REAL DEFAULT 0")),
        "classes": (("class_no", "INTEGER DEFAULT 0"), ("cohort", "INTEGER DEFAULT 0")),
        "users": (("employee_no", "TEXT DEFAULT ''"), ("left_at", "REAL DEFAULT 0"), ("left_reason", "TEXT DEFAULT ''"),
                  ("email", "TEXT DEFAULT ''")),
        "parent_links": (("is_primary", "INTEGER DEFAULT 0"), ("bind_method", "TEXT DEFAULT 'code'"), ("bound_by", "INTEGER")),
    }
    for t, cs in specs.items():
        have = cols(t)
        for c, ddl in cs:
            if c not in have:
                conn.execute(f"ALTER TABLE {t} ADD COLUMN {c} {ddl}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_student_idno ON students(school_id, id_type, id_no_hmac) WHERE id_no_hmac!=''")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_user_employee_no ON users(school_id, employee_no) WHERE employee_no!=''")

    # 班级：班号（从名称里的“（3）班 / 3班”取）、届别
    for c in conn.execute("SELECT id, school_id, name, grade_no FROM classes WHERE COALESCE(cohort,0)=0 AND COALESCE(grade_no,0)>0 "
                          "AND COALESCE(archived,0)=0").fetchall():
        coh = cohort_of_class(dict(c))
        conn.execute("UPDATE classes SET cohort=? WHERE id=?", (coh, c["id"]))
    for c in conn.execute("SELECT id, name FROM classes WHERE COALESCE(class_no,0)=0").fetchall():
        m = re.search(r"[（(]?(\d{1,2})[）)]?\s*班", c["name"] or "")
        if m:
            conn.execute("UPDATE classes SET class_no=? WHERE id=?", (int(m.group(1)), c["id"]))
    # 学生：届别跟班级；退学时间、毕业时间按学籍状态补一个时间（无法得知真实日期，用升级时间）
    conn.execute("""UPDATE students SET cohort=(SELECT c.cohort FROM classes c WHERE c.id=students.class_id)
                    WHERE COALESCE(cohort,0)=0 AND class_id IS NOT NULL""")
    now = db.now()
    conn.execute("UPDATE students SET withdrawn_at=? WHERE enroll_status='withdrawn' AND COALESCE(withdrawn_at,0)=0", (now,))
    conn.execute("UPDATE students SET graduated_at=? WHERE enroll_status='graduated' AND COALESCE(graduated_at,0)=0", (now,))
    # 家长：每个学生最早绑定的家长为主联系人
    conn.execute("""UPDATE parent_links SET is_primary=1 WHERE rowid IN (
                      SELECT p.rowid FROM parent_links p WHERE NOT EXISTS (SELECT 1 FROM parent_links q WHERE q.student_id=p.student_id AND q.is_primary=1)
                      AND p.created_at=(SELECT MIN(created_at) FROM parent_links r WHERE r.student_id=p.student_id))""")
    conn.execute("""UPDATE parent_links SET is_primary=0 WHERE is_primary=1 AND rowid NOT IN (
                      SELECT MIN(rowid) FROM parent_links WHERE is_primary=1 GROUP BY student_id)""")
    # 职务履历：现有职务补一条任期开始记录
    for r in conn.execute("""SELECT * FROM staff_roles sr WHERE NOT EXISTS (SELECT 1 FROM staff_role_history h WHERE h.school_id=sr.school_id
                             AND h.user_id=sr.user_id AND h.role_type=sr.role_type AND h.division=COALESCE(sr.division,'')
                             AND h.grade=COALESCE(sr.grade,'') AND h.subject=COALESCE(sr.subject,'') AND h.end_ts=0)""").fetchall():
        conn.execute("""INSERT INTO staff_role_history (school_id, user_id, role_type, division, grade, subject, start_ts, end_ts, created_at)
                        VALUES (?,?,?,?,?,?,?,0,?)""", (r["school_id"], r["user_id"], r["role_type"], r["division"] or "", r["grade"] or "",
                                                       r["subject"] or "", r["created_at"] or now, now))


# ---------------------------------------------------------------- 修改学生档案
def profile_changes(st: dict, b: dict) -> tuple[dict, list[str]]:
    """学生档案里证件、届别、类别的修改（班主任及以上）。返回要写入的字段和操作日志说明（日志不含证件号）。

    - 证件号：传入非空 id_no 表示登记 / 更换；clear_id_no=true 表示清空。只改证件类型不改号码时，需要重新输入号码。
    """
    fields, notes = {}, []
    if str(b.get("id_no") or "").strip():
        f = id_fields(st["school_id"], b.get("id_type") or st.get("id_type"), b["id_no"], exclude_student=st["id"])
        if f["id_no_hmac"] != (st.get("id_no_hmac") or "") or f["id_type"] != (st.get("id_type") or "id_card"):
            fields.update(f)
            notes.append(("更换" if st.get("id_no_last4") else "登记") + f"证件号（{ID_TYPES[f['id_type']]}，尾号 {f['id_no_last4']}）")
    elif b.get("clear_id_no") and st.get("id_no_last4"):
        fields.update(id_type="id_card", id_no_enc="", id_no_hmac="", id_no_last4="")
        notes.append("清空证件号")
    if "cohort" in b:
        n = check_cohort(b["cohort"])
        if n != int(st.get("cohort") or 0):
            fields["cohort"] = n
            notes.append(f"届别 {st.get('cohort') or '—'} → {n or '—'}")
    if "category" in b:
        cat = str(b.get("category") or "regular")
        if cat not in CATEGORIES:
            raise ValueError("学生类别只能是：" + " / ".join(CATEGORIES.values()))
        if cat != (st.get("category") or "regular"):
            fields["category"] = cat
            notes.append(f"类别改为 {CATEGORIES[cat]}")
    return fields, notes


def status_time_fields(old: str, new: str) -> dict:
    """学籍状态变化时同步退学时间、毕业时间。"""
    now = db.now()
    out = {}
    if new == "withdrawn":
        out["withdrawn_at"] = now
    elif old == "withdrawn":
        out["withdrawn_at"] = 0
    if new == "graduated":
        out["graduated_at"] = now
    elif old == "graduated":
        out["graduated_at"] = 0
    return out


def student_view(st: dict, can_see: bool) -> dict:
    """学生列表 / 详情里附加的档案字段。证件信息只给班主任及以上看后 4 位。"""
    out = {"cohort": st.get("cohort") or 0, "category": st.get("category") or "regular", "entry_year": st.get("entry_year") or 0,
           "withdrawn_at": st.get("withdrawn_at") or 0, "graduated_at": st.get("graduated_at") or 0}
    out.update(public_id(st, can_see))
    return out


def can_see_sensitive(u: dict, class_id: int | None) -> bool:
    """敏感字段（证件号后 4 位、完整号码）：班主任及以上——校长、本学部负责人、本年级负责人、本班班主任。

    平台管理员代管学校时不能查看（v1.1 角色权限 R1：平台代管默认不接触学生敏感信息）。
    """
    from . import auth
    if u.get("acting_super") or u.get("role") not in ("admin", "teacher"):
        return False
    if not class_id:
        return auth.staff_capabilities(u)["is_principal"]
    if auth.is_class_manager(u, class_id):
        return True
    c = db.one("SELECT school_id, division, grade FROM classes WHERE id=?", class_id)
    if not c or c["school_id"] != u.get("school_id"):
        return False
    return bool(db.one("""SELECT 1 AS x FROM staff_roles WHERE school_id=? AND user_id=? AND role_type='grade_head'
                          AND COALESCE(grade,'')=? AND (COALESCE(division,'')='' OR division=?)""",
                       c["school_id"], u["id"], c["grade"] or "", c["division"] or ""))


# ---------------------------------------------------------------- 教职工字段
def staff_fields(school_id: int, b: dict, exclude_user: int = 0) -> dict:
    """工号（全校唯一，可空）、邮箱。只处理 b 里出现的键。"""
    out = {}
    if "employee_no" in b:
        no = re.sub(r"\s+", "", str(b.get("employee_no") or ""))[:30]
        if no and db.one("SELECT name FROM users WHERE school_id=? AND employee_no=? AND id!=?", school_id, no, exclude_user):
            who = db.one("SELECT name FROM users WHERE school_id=? AND employee_no=? AND id!=?", school_id, no, exclude_user)["name"]
            raise ValueError(f"工号 {no} 已经属于 {who}")
        out["employee_no"] = no
    if "email" in b:
        em = str(b.get("email") or "").strip()[:80]
        if em and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", em):
            raise ValueError("邮箱格式不正确")
        out["email"] = em
    return out



def apply_student_view(r: dict, can_see: bool) -> dict:
    """就地整理列表中的一行：按权限补上脱敏后的证件信息和档案字段，并去掉原始证件字段。"""
    r.update(student_view(r, can_see))
    for k in ("id_no_last4", "id_no_enc", "id_no_hmac"):
        r.pop(k, None)
    if not can_see:
        r.pop("id_type", None)
    return r
