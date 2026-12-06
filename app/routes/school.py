"""学校管理员：全校概览、班级、学生与家长、教师、本校操作日志。所有查询都限定在本校。

平台管理员带 X-School 头时也会走到这里（以该校管理员身份），见 auth.acting_admin。
"""
from __future__ import annotations

from starlette.requests import Request
from starlette.routing import Route

from .. import auth, db, sysconf
from .common import body, class_students, import_students, me, ok, pint


def _sid(request: Request) -> int:
    return me(request)["school_id"]


def _own_class(request: Request, class_id) -> dict:
    c = db.one("SELECT * FROM classes WHERE id=? AND school_id=?", int(class_id or 0), _sid(request))
    if not c:
        raise LookupError("班级不存在")
    return c


def _own_student(request: Request, student_id) -> dict:
    st = db.one("SELECT * FROM students WHERE id=? AND school_id=?", int(student_id or 0), _sid(request))
    if not st:
        raise LookupError("学生不存在")
    return st


def _own_teacher(request: Request, uid) -> dict:
    t = db.one("SELECT * FROM users WHERE id=? AND school_id=? AND role='teacher'", int(uid or 0), _sid(request))
    if not t:
        raise LookupError("教师不存在")
    return t


# ---------------------------------------------------------------- 概览
def _filters(request: Request, alias_exam: str = "e") -> tuple[str, list]:
    """概览筛选：时间范围（天）、年级、学科。返回附加到 submissions/exams 查询上的条件。"""
    p = request.query_params
    conds, args = [], []
    days = int(p.get("days") or 0)
    if days > 0:
        conds.append(f"{alias_exam}.created_at>=?")
        args.append(db.now() - days * 86400)
    if p.get("subject"):
        conds.append(f"{alias_exam}.subject=?")
        args.append(p["subject"])
    return ("".join(" AND " + c for c in conds), args)


@auth.require("admin")
async def overview(request: Request):
    sid = _sid(request)
    grade = request.query_params.get("grade", "")
    school = db.one("SELECT * FROM schools WHERE id=?", sid)
    counts = {r["role"]: r["n"] for r in db.q("SELECT role, COUNT(*) AS n FROM users WHERE school_id=? GROUP BY role", sid)}
    parents = db.one("""SELECT COUNT(DISTINCT p.parent_id) AS n FROM parent_links p JOIN students s ON s.id=p.student_id
                        WHERE s.school_id=?""", sid)["n"]
    fcond, fargs = _filters(request)
    gcond, gargs = (" AND c.grade=?", [grade]) if grade else ("", [])
    # 按答卷加权：每份已批改且已关联学生的答卷权重相同
    classes = db.q(f"""SELECT c.id, c.name, c.grade,
                      (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id) AS students,
                      (SELECT COUNT(*) FROM submissions x JOIN students s ON s.id=x.student_id JOIN exams e ON e.id=x.exam_id
                       WHERE s.class_id=c.id AND x.status='done'{fcond}) AS graded,
                      (SELECT AVG(x.total / NULLIF(x.max_total, 0)) FROM submissions x JOIN students s ON s.id=x.student_id JOIN exams e ON e.id=x.exam_id
                       WHERE s.class_id=c.id AND x.status='done'{fcond}) AS rate
                      FROM classes c WHERE c.school_id=?{gcond} ORDER BY c.grade, c.name""", *fargs, *fargs, sid, *gargs)
    overall = db.one(f"""SELECT AVG(x.total / NULLIF(x.max_total, 0)) AS rate, COUNT(*) AS n FROM submissions x
                        JOIN students s ON s.id=x.student_id JOIN exams e ON e.id=x.exam_id LEFT JOIN classes c ON c.id=s.class_id
                        WHERE s.school_id=? AND x.status='done'{fcond}{gcond}""", sid, *fargs, *gargs)
    exams = db.q(f"""SELECT e.id, e.title, e.subject, e.created_at, u.name AS teacher, u.status AS teacher_status,
                    (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id AND s.status='done') AS graded,
                    (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id AND s.status='done' AND s.needs_review=1 AND s.published=0) AS review,
                    (SELECT AVG(s.total / NULLIF(s.max_total, 0)) FROM submissions s WHERE s.exam_id=e.id AND s.status='done' AND s.student_id IS NOT NULL) AS rate
                    FROM exams e LEFT JOIN users u ON u.id=e.owner_id WHERE e.school_id=?{fcond} ORDER BY e.id DESC LIMIT 10""", sid, *fargs)
    todo = {
        "unassigned": db.one("SELECT COUNT(*) AS n FROM students WHERE school_id=? AND class_id IS NULL", sid)["n"],
        "unregistered": db.one("SELECT COUNT(*) AS n FROM students WHERE school_id=? AND user_id IS NULL", sid)["n"],
        "orphan_exams": db.one("""SELECT COUNT(*) AS n FROM exams e LEFT JOIN users u ON u.id=e.owner_id
                                  WHERE e.school_id=? AND (u.id IS NULL OR u.status!='active')""", sid)["n"],
        "classes_without_teacher": db.one("""SELECT COUNT(*) AS n FROM classes c WHERE c.school_id=? AND NOT EXISTS
                                             (SELECT 1 FROM class_teachers ct WHERE ct.class_id=c.id)""", sid)["n"],
        "to_review": db.one("""SELECT COUNT(*) AS n FROM submissions x JOIN exams e ON e.id=x.exam_id
                               WHERE e.school_id=? AND x.status='done' AND x.needs_review=1 AND x.published=0""", sid)["n"],
        "failed": db.one("""SELECT COUNT(*) AS n FROM submissions x JOIN exams e ON e.id=x.exam_id
                            WHERE e.school_id=? AND x.status='error'""", sid)["n"],
    }
    return ok({"school": {"id": school["id"], "name": school["name"], "teacher_code": school["teacher_code"]},
               "teachers": counts.get("teacher", 0), "admins": counts.get("admin", 0),
               "students": db.one("SELECT COUNT(*) AS n FROM students WHERE school_id=?", sid)["n"],
               "student_accounts": counts.get("student", 0), "parents": parents,
               "exam_count": db.one("SELECT COUNT(*) AS n FROM exams WHERE school_id=?", sid)["n"],
               "avg_rate": round(overall["rate"], 3) if overall and overall["rate"] is not None else None,
               "graded": overall["n"] if overall else 0,
               "recent_exams": exams, "classes": classes, "todo": todo,
               "grades": [r["grade"] for r in db.q("SELECT DISTINCT grade FROM classes WHERE school_id=? AND grade!='' ORDER BY grade", sid)],
               "subjects": [r["subject"] for r in db.q("SELECT DISTINCT subject FROM exams WHERE school_id=? AND subject!='' ORDER BY subject", sid)]})


@auth.require("admin")
async def reset_teacher_code(request: Request):
    db.update("schools", "id=?", (_sid(request),), teacher_code=auth.new_code(6, "schools", "teacher_code"))
    sysconf.audit(request, "school_update", "教师邀请码", "重置")
    return ok()


# ---------------------------------------------------------------- 班级
@auth.require("admin")
async def classes_list(request: Request):
    rows = db.q("""SELECT c.*, (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id) AS students,
                   (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id AND s.user_id IS NOT NULL) AS registered
                   FROM classes c WHERE c.school_id=? ORDER BY c.grade, c.name""", _sid(request))
    for r in rows:
        r["teachers"] = db.q("""SELECT u.id, u.name, u.status, ct.subject FROM class_teachers ct JOIN users u ON u.id=ct.user_id
                                WHERE ct.class_id=? ORDER BY u.id""", r["id"])
    return ok(rows)


def _check_class_name(sid: int, name: str, exclude: int = 0) -> str:
    name = name.strip()[:30]
    if not name:
        raise ValueError("请填写班级名称")
    if db.one("SELECT id FROM classes WHERE school_id=? AND lower(trim(name))=lower(?) AND id!=?", sid, name, exclude):
        raise ValueError(f"本校已经有名为“{name}”的班级")
    return name


@auth.require("admin")
async def classes_create(request: Request):
    b = await body(request)
    name = _check_class_name(_sid(request), str(b.get("name", "")))
    cid = db.insert("classes", school_id=_sid(request), name=name, grade=str(b.get("grade", "")).strip()[:20],
                    invite_code=auth.new_code(6, "classes", "invite_code"), created_at=db.now())
    sysconf.audit(request, "class_create", name)
    return ok({"id": cid})


@auth.require("admin")
async def classes_patch(request: Request):
    c = _own_class(request, pint(request))
    b = await body(request)
    fields = {}
    if "name" in b:
        fields["name"] = _check_class_name(c["school_id"], str(b["name"]), c["id"])
    if "grade" in b:                       # 允许清空年级
        fields["grade"] = str(b["grade"] or "").strip()[:20]
    if b.get("reset_code"):
        fields["invite_code"] = auth.new_code(6, "classes", "invite_code")
    db.update("classes", "id=?", (c["id"],), **fields)
    if fields:
        sysconf.audit(request, "class_update", c["name"], "；".join("重置邀请码" if k == "invite_code" else f"{k}={v}" for k, v in fields.items()))
    return ok()


@auth.require("admin")
async def classes_delete(request: Request):
    """删除班级。班里还有学生时，必须指定 move_to（转入的班级），避免学生变成无人能管的“孤儿”。"""
    c = _own_class(request, pint(request))
    b = {}
    try:
        b = await body(request)
    except ValueError:
        pass
    n = db.one("SELECT COUNT(*) AS n FROM students WHERE class_id=?", c["id"])["n"]
    target = None
    if n:
        if not b.get("move_to"):
            raise ValueError(f"{c['name']} 还有 {n} 名学生，请先选择把他们转入哪个班级")
        target = _own_class(request, b["move_to"])
        if target["id"] == c["id"]:
            raise ValueError("不能转入被删除的班级本身")
    with db.tx():
        if target:
            db.run("UPDATE students SET class_id=? WHERE class_id=?", target["id"], c["id"])
        db.run("DELETE FROM class_teachers WHERE class_id=?", c["id"])
        db.run("DELETE FROM classes WHERE id=?", c["id"])
    sysconf.audit(request, "class_delete", c["name"], f"{n} 名学生转入 {target['name']}" if target else "空班")
    return ok({"moved": n})


def _mask_phone(phone: str | None) -> str:
    p = str(phone or "").strip()
    if len(p) >= 7:
        return p[:3] + "****" + p[-4:]
    return p


@auth.require("admin")
async def class_students_list(request: Request):
    c = _own_class(request, pint(request))
    rows = class_students(c["id"])
    for r in rows:
        plist = db.q("""SELECT u.id, u.name, u.phone, p.relation FROM parent_links p JOIN users u ON u.id=p.parent_id
                        WHERE p.student_id=?""", r["id"])
        for p in plist:
            p["phone"] = _mask_phone(p.get("phone"))
        r["parent_list"] = plist
    return ok(rows)


@auth.require("admin")
async def class_students_import(request: Request):
    c = _own_class(request, pint(request))
    b = await body(request)
    r = import_students(c["school_id"], c["id"], b.get("text", ""), move=bool(b.get("move")))
    sysconf.audit(request, "students_import", c["name"], f'新增 {r["added"]}，更新 {r["updated"]}，转入 {r["moved"]}，冲突 {len(r["conflicts"])}')
    return ok(r)


# ---------------------------------------------------------------- 学生与家长
@auth.require("admin")
async def students_list(request: Request):
    sid, p = _sid(request), request.query_params
    conds, args = ["s.school_id=?"], [sid]
    if p.get("q"):
        conds.append("(s.student_no LIKE ? OR s.name LIKE ? OR u.login LIKE ?)")
        args += [f"%{p['q'].strip()}%"] * 3
    if p.get("class_id") == "none":
        conds.append("s.class_id IS NULL")
    elif p.get("class_id"):
        conds.append("s.class_id=?")
        args.append(int(p["class_id"]))
    if p.get("registered") == "1":
        conds.append("s.user_id IS NOT NULL")
    elif p.get("registered") == "0":
        conds.append("s.user_id IS NULL")
    if p.get("status") == "disabled":
        conds.append("u.status='disabled'")
    where = " AND ".join(conds)
    size, page = 50, max(1, int(p.get("page") or 1))
    total = db.one(f"SELECT COUNT(*) AS n FROM students s LEFT JOIN users u ON u.id=s.user_id WHERE {where}", *args)["n"]
    rows = db.q(f"""SELECT s.id, s.student_no, s.name, s.class_id, c.name AS class_name, s.bind_code, s.user_id,
                   u.login, u.status AS account_status,
                   (SELECT MAX(created_at) FROM sessions x WHERE x.user_id=s.user_id) AS last_login,
                   (SELECT COUNT(*) FROM submissions x WHERE x.student_id=s.id) AS exams
                   FROM students s LEFT JOIN classes c ON c.id=s.class_id LEFT JOIN users u ON u.id=s.user_id
                   WHERE {where} ORDER BY c.name IS NULL DESC, c.grade, c.name, s.student_no LIMIT ? OFFSET ?""", *args, size, (page - 1) * size)
    for r in rows:
        plist = db.q("""SELECT u.id, u.name, u.phone, u.status, p.relation, p.created_at FROM parent_links p
                        JOIN users u ON u.id=p.parent_id WHERE p.student_id=? ORDER BY p.created_at""", r["id"])
        for p in plist:
            p["phone"] = _mask_phone(p.get("phone"))
        r["parents"] = plist
    return ok({"rows": rows, "total": total, "page": page, "size": size,
               "unassigned": db.one("SELECT COUNT(*) AS n FROM students WHERE school_id=? AND class_id IS NULL", sid)["n"]})


@auth.require("admin")
async def students_create(request: Request):
    b = await body(request)
    c = _own_class(request, b.get("class_id"))
    no, name = str(b.get("student_no", "")).strip()[:30], str(b.get("name", "")).strip()[:30]
    if not no or not name:
        raise ValueError("请填写学号和姓名")
    if db.one("SELECT id FROM students WHERE school_id=? AND student_no=?", c["school_id"], no):
        raise ValueError(f"学号 {no} 已经存在")
    stid = db.insert("students", school_id=c["school_id"], class_id=c["id"], student_no=no, name=name,
                     bind_code=auth.new_code(8, "students", "bind_code"))
    sysconf.audit(request, "student_create", f"{name}（{no}）", c["name"])
    return ok({"id": stid})


@auth.require("admin")
async def student_patch(request: Request):
    st = _own_student(request, pint(request))
    b = await body(request)
    fields, notes = {}, []
    if b.get("class_id"):
        c = _own_class(request, b["class_id"])
        if c["id"] != st["class_id"]:
            fields["class_id"] = c["id"]
            notes.append(f"转入 {c['name']}")
    if str(b.get("name", "")).strip() and b["name"].strip() != st["name"]:
        fields["name"] = b["name"].strip()[:30]
        notes.append(f"姓名改为 {fields['name']}")
    if str(b.get("student_no", "")).strip() and b["student_no"].strip() != st["student_no"]:
        no = b["student_no"].strip()[:30]
        if db.one("SELECT id FROM students WHERE school_id=? AND student_no=? AND id!=?", st["school_id"], no, st["id"]):
            raise ValueError(f"学号 {no} 已经存在")
        fields["student_no"] = no
        notes.append(f"学号改为 {no}")
    if b.get("reset_bind_code"):
        fields["bind_code"] = auth.new_code(8, "students", "bind_code")
        notes.append("重置家长绑定码")
    with db.tx():
        db.update("students", "id=?", (st["id"],), **fields)
        if st["user_id"]:
            if "name" in fields:
                db.update("users", "id=?", (st["user_id"],), name=fields["name"])
            if b.get("account_status") in ("active", "disabled"):
                db.update("users", "id=?", (st["user_id"],), status=b["account_status"])
                if b["account_status"] == "disabled":
                    db.run("DELETE FROM sessions WHERE user_id=?", st["user_id"])
                notes.append("停用学生账号" if b["account_status"] == "disabled" else "启用学生账号")
    if notes:
        sysconf.audit(request, "student_update", f'{st["name"]}（{st["student_no"]}）', "；".join(notes))
    return ok()


@auth.require("admin")
async def students_move(request: Request):
    b = await body(request)
    c = _own_class(request, b.get("class_id"))
    raw_ids = b.get("ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ValueError("请选择学生")
    ids = [int(i) for i in raw_ids][:500]
    n = 0
    with db.tx():
        for i in ids:
            if db.one("SELECT id FROM students WHERE id=? AND school_id=?", i, c["school_id"]):
                db.run("UPDATE students SET class_id=? WHERE id=?", c["id"], i)
                n += 1
    sysconf.audit(request, "student_update", f"{n} 名学生", f"批量转入 {c['name']}")
    return ok({"moved": n})


@auth.require("admin")
async def student_delete(request: Request):
    """删除误导入的学生档案（连同学生账号和家长绑定）。已经有答卷的学生不能删除，只能转班或停用账号。"""
    st = _own_student(request, pint(request))
    n = db.one("SELECT COUNT(*) AS n FROM submissions WHERE student_id=?", st["id"])["n"]
    if n:
        raise ValueError(f"{st['name']} 已有 {n} 份答卷，不能删除；可以转班或停用账号")
    with db.tx():
        db.run("DELETE FROM parent_links WHERE student_id=?", st["id"])
        if st["user_id"]:
            db.run("DELETE FROM sessions WHERE user_id=?", st["user_id"])
            db.run("DELETE FROM users WHERE id=?", st["user_id"])
        db.run("DELETE FROM students WHERE id=?", st["id"])
    sysconf.audit(request, "student_delete", f'{st["name"]}（{st["student_no"]}）')
    return ok()


@auth.require("admin")
async def unlink_parent(request: Request):
    b = await body(request)
    st = _own_student(request, b.get("student_id"))
    parent = db.one("SELECT name FROM users WHERE id=?", int(b.get("parent_id", 0))) or {"name": "?"}
    db.run("DELETE FROM parent_links WHERE student_id=? AND parent_id=?", st["id"], int(b.get("parent_id", 0)))
    sysconf.audit(request, "parent_unlink", f'{st["name"]} ↔ {parent["name"]}')
    return ok()


# ---------------------------------------------------------------- 教师
@auth.require("admin")
async def teachers_list(request: Request):
    rows = db.q("""SELECT id, role, login, name, phone, status, created_at,
                   (SELECT MAX(created_at) FROM sessions x WHERE x.user_id=users.id) AS last_login
                   FROM users WHERE school_id=? AND role IN ('teacher','admin') ORDER BY role DESC, status, id""", _sid(request))
    for r in rows:
        r["classes"] = db.q("""SELECT c.id, c.name, ct.subject FROM class_teachers ct JOIN classes c ON c.id=ct.class_id
                               WHERE ct.user_id=? ORDER BY c.name""", r["id"])
        r["exams"] = db.one("SELECT COUNT(*) AS n FROM exams WHERE owner_id=?", r["id"])["n"]
    return ok(rows)


def _set_classes(request: Request, tid: int, items: list) -> None:
    seen = {}
    for it in items:
        c = db.one("SELECT id FROM classes WHERE id=? AND school_id=?", int(it.get("class_id", 0)), _sid(request))
        if c and c["id"] not in seen:                       # 同一班级只保留一条
            seen[c["id"]] = str(it.get("subject", "")).strip()[:20]
    db.run("DELETE FROM class_teachers WHERE user_id=?", tid)
    for cid, subj in seen.items():
        db.insert("class_teachers", class_id=cid, user_id=tid, subject=subj)


@auth.require("admin")
async def teachers_create(request: Request):
    """学校管理员直接创建教师账号（不必等教师用邀请码注册）。"""
    b = await body(request)
    with db.tx():
        uid = auth.create_user("teacher", b.get("login"), b.get("password"), str(b.get("name", "")).strip(), _sid(request), b.get("phone", ""))
        if isinstance(b.get("classes"), list):
            _set_classes(request, uid, b["classes"])
    sysconf.audit(request, "teacher_create", f'{b.get("name")}（{b.get("login")}）')
    return ok({"id": uid})


@auth.require("admin")
async def teachers_patch(request: Request):
    t = _own_teacher(request, pint(request))
    b = await body(request)
    notes = []
    with db.tx():
        if b.get("status") in ("active", "disabled") and b["status"] != t["status"]:
            db.update("users", "id=?", (t["id"],), status=b["status"])
            if b["status"] == "disabled":
                db.run("DELETE FROM sessions WHERE user_id=?", t["id"])
            notes.append("停用" if b["status"] == "disabled" else "启用")
        if str(b.get("name", "")).strip() and b["name"].strip() != t["name"]:
            db.update("users", "id=?", (t["id"],), name=b["name"].strip()[:40])
            notes.append(f"姓名改为 {b['name'].strip()}")
        if "phone" in b and str(b["phone"] or "").strip() != (t["phone"] or ""):
            db.update("users", "id=?", (t["id"],), phone=str(b["phone"] or "").strip()[:20])
            notes.append("修改手机号")
        if isinstance(b.get("classes"), list):
            _set_classes(request, t["id"], b["classes"])
            notes.append("调整任教班级")
    if notes:
        sysconf.audit(request, "teacher_update", f'{t["name"]}（{t["login"]}）', "；".join(notes))
    return ok()


@auth.require("admin")
async def teachers_transfer(request: Request):
    """把一位教师名下的考试移交给本校另一位在职教师（用于离职、调岗）。"""
    src = _own_teacher(request, pint(request))
    b = await body(request)
    dst = _own_teacher(request, b.get("to"))
    if dst["id"] == src["id"]:
        raise ValueError("请选择另一位教师")
    if dst["status"] != "active":
        raise ValueError("只能移交给在职（未停用）的教师")
    ids = b.get("exam_ids")
    if "exam_ids" in b and ids is not None:
        if not isinstance(ids, list) or not ids:
            raise ValueError("请至少选择一场考试")
        ids = [int(i) for i in ids]
        marks = ",".join("?" * len(ids))
        n = db.one(f"SELECT COUNT(*) AS n FROM exams WHERE owner_id=? AND id IN ({marks})", src["id"], *ids)["n"]
        db.run(f"UPDATE exams SET owner_id=? WHERE owner_id=? AND id IN ({marks})", dst["id"], src["id"], *ids)
    else:
        n = db.one("SELECT COUNT(*) AS n FROM exams WHERE owner_id=?", src["id"])["n"]
        db.run("UPDATE exams SET owner_id=? WHERE owner_id=?", dst["id"], src["id"])
    sysconf.audit(request, "exam_transfer", f'{src["name"]} → {dst["name"]}', f"{n} 场考试")
    return ok({"moved": n})


@auth.require("admin")
async def teacher_exams(request: Request):
    t = _own_teacher(request, pint(request))
    return ok(db.q("""SELECT e.id, e.title, e.subject, e.created_at,
                      (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id) AS nsub
                      FROM exams e WHERE e.owner_id=? ORDER BY e.id DESC""", t["id"]))


@auth.require("admin")
async def reset_password(request: Request):
    """重置本校教师或学生的密码。"""
    uid = pint(request)
    u = db.one("SELECT * FROM users WHERE id=? AND school_id=? AND role IN ('teacher','student')", uid, _sid(request))
    if not u:
        raise LookupError("账号不存在")
    b = await body(request)
    auth.validate_password(b.get("password", ""))
    db.update("users", "id=?", (uid,), password_hash=auth.hash_password(b["password"]), token_version=u["token_version"] + 1)
    sysconf.audit(request, "user_password_reset", f'{u["name"]}（{u["login"]}）')
    return ok()


# ---------------------------------------------------------------- 本校操作日志
_PLATFORM_ONLY_AUDIT = (
    "model_save", "model_delete", "routes_save", "models_import", "system_update", "super_create",
    "school_create", "school_admin_add", "demo_create", "school_enter",
)


@auth.require("admin")
async def audit_list(request: Request):
    p = request.query_params
    marks = ",".join("?" * len(_PLATFORM_ONLY_AUDIT))
    conds, args = ["a.school_id=?", f"a.action NOT IN ({marks})"], [_sid(request), *_PLATFORM_ONLY_AUDIT]
    if p.get("action"):
        conds.append("a.action=?")
        args.append(p["action"])
    if p.get("q"):
        conds.append("(a.user_name LIKE ? OR a.target LIKE ? OR a.detail LIKE ?)")
        args += [f"%{p['q'].strip()}%"] * 3
    where = " AND ".join(conds)
    size, page = 50, max(1, int(p.get("page") or 1))
    total = db.one(f"SELECT COUNT(*) AS n FROM audit_logs a WHERE {where}", *args)["n"]
    rows = db.q(f"SELECT a.* FROM audit_logs a WHERE {where} ORDER BY a.id DESC LIMIT ? OFFSET ?", *args, size, (page - 1) * size)
    for r in rows:
        r["action_name"] = sysconf.ACTIONS.get(r["action"], r["action"])
        if r.get("role") == "super":          # 平台运营方的 IP 不对学校展示
            r["ip"] = ""
    return ok({"rows": rows, "total": total, "page": page, "size": size,
               "actions": {k: v for k, v in sysconf.ACTIONS.items() if k not in _PLATFORM_ONLY_AUDIT}})


routes = [
    Route("/api/school/overview", overview),
    Route("/api/school/teacher-code/reset", reset_teacher_code, methods=["POST"]),
    Route("/api/school/classes", classes_list), Route("/api/school/classes", classes_create, methods=["POST"]),
    Route("/api/school/classes/{id:int}", classes_patch, methods=["PATCH"]),
    Route("/api/school/classes/{id:int}", classes_delete, methods=["DELETE"]),
    Route("/api/school/classes/{id:int}/students", class_students_list),
    Route("/api/school/classes/{id:int}/students/import", class_students_import, methods=["POST"]),
    Route("/api/school/students", students_list), Route("/api/school/students", students_create, methods=["POST"]),
    Route("/api/school/students/move", students_move, methods=["POST"]),
    Route("/api/school/students/{id:int}", student_patch, methods=["PATCH"]),
    Route("/api/school/students/{id:int}", student_delete, methods=["DELETE"]),
    Route("/api/school/parent-links/delete", unlink_parent, methods=["POST"]),
    Route("/api/school/teachers", teachers_list), Route("/api/school/teachers", teachers_create, methods=["POST"]),
    Route("/api/school/teachers/{id:int}", teachers_patch, methods=["PATCH"]),
    Route("/api/school/teachers/{id:int}/exams", teacher_exams),
    Route("/api/school/teachers/{id:int}/transfer", teachers_transfer, methods=["POST"]),
    Route("/api/school/users/{id:int}/password", reset_password, methods=["POST"]),
    Route("/api/school/audit", audit_list),
]
