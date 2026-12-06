"""学校管理员：班级、教师、学生与家长、全校概览。所有查询都限定在本校。"""
from __future__ import annotations

import statistics

from starlette.requests import Request
from starlette.routing import Route

from .. import auth, db, sysconf
from .common import body, class_students, import_students, me, ok, pint


def _sid(request: Request) -> int:
    return me(request)["school_id"]


def _own_class(request: Request, class_id: int) -> dict:
    c = db.one("SELECT * FROM classes WHERE id=? AND school_id=?", class_id, _sid(request))
    if not c:
        raise LookupError("班级不存在")
    return c


@auth.require("admin")
async def overview(request: Request):
    sid = _sid(request)
    school = db.one("SELECT * FROM schools WHERE id=?", sid)
    counts = {r["role"]: r["n"] for r in db.q("SELECT role, COUNT(*) AS n FROM users WHERE school_id=? GROUP BY role", sid)}
    parents = db.one("""SELECT COUNT(DISTINCT p.parent_id) AS n FROM parent_links p JOIN students s ON s.id=p.student_id
                        WHERE s.school_id=?""", sid)["n"]
    exams = db.q("""SELECT e.id, e.title, e.subject, e.created_at, u.name AS teacher,
                    (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id AND s.status='done') AS graded,
                    (SELECT AVG(s.total / NULLIF(s.max_total, 0)) FROM submissions s WHERE s.exam_id=e.id AND s.status='done') AS rate
                    FROM exams e LEFT JOIN users u ON u.id=e.owner_id WHERE e.school_id=? ORDER BY e.id DESC LIMIT 10""", sid)
    classes = db.q("""SELECT c.id, c.name, c.grade,
                      (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id) AS students,
                      (SELECT AVG(x.total / NULLIF(x.max_total, 0)) FROM submissions x JOIN students s ON s.id=x.student_id
                       WHERE s.class_id=c.id AND x.status='done') AS rate
                      FROM classes c WHERE c.school_id=? ORDER BY c.grade, c.name""", sid)
    rates = [c["rate"] for c in classes if c["rate"] is not None]
    return ok({"school": {"id": school["id"], "name": school["name"], "teacher_code": school["teacher_code"]},
               "teachers": counts.get("teacher", 0), "admins": counts.get("admin", 0),
               "students": db.one("SELECT COUNT(*) AS n FROM students WHERE school_id=?", sid)["n"],
               "student_accounts": counts.get("student", 0), "parents": parents,
               "exam_count": db.one("SELECT COUNT(*) AS n FROM exams WHERE school_id=?", sid)["n"],
               "avg_rate": round(statistics.mean(rates), 3) if rates else None,
               "recent_exams": exams, "classes": classes})


@auth.require("admin")
async def reset_teacher_code(request: Request):
    db.update("schools", "id=?", (_sid(request),), teacher_code=auth.new_code(6, "schools", "teacher_code"))
    return ok()


# ---------------------------------------------------------------- 班级
@auth.require("admin")
async def classes_list(request: Request):
    rows = db.q("""SELECT c.*, (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id) AS students,
                   (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id AND s.user_id IS NOT NULL) AS registered
                   FROM classes c WHERE c.school_id=? ORDER BY c.grade, c.name""", _sid(request))
    for r in rows:
        r["teachers"] = db.q("""SELECT u.id, u.name, ct.subject FROM class_teachers ct JOIN users u ON u.id=ct.user_id
                                WHERE ct.class_id=?""", r["id"])
    return ok(rows)


@auth.require("admin")
async def classes_create(request: Request):
    b = await body(request)
    name = str(b.get("name", "")).strip()
    if not name:
        raise ValueError("请填写班级名称")
    cid = db.insert("classes", school_id=_sid(request), name=name, grade=str(b.get("grade", "")).strip(),
                    invite_code=auth.new_code(6, "classes", "invite_code"), created_at=db.now())
    return ok({"id": cid})


@auth.require("admin")
async def classes_patch(request: Request):
    c = _own_class(request, pint(request))
    b = await body(request)
    fields = {k: str(b[k]).strip() for k in ("name", "grade") if k in b and str(b[k]).strip()}
    if b.get("reset_code"):
        fields["invite_code"] = auth.new_code(6, "classes", "invite_code")
    db.update("classes", "id=?", (c["id"],), **fields)
    return ok()


@auth.require("admin")
async def classes_delete(request: Request):
    c = _own_class(request, pint(request))
    with db.tx():
        db.run("UPDATE students SET class_id=NULL WHERE class_id=?", c["id"])
        db.run("DELETE FROM class_teachers WHERE class_id=?", c["id"])
        db.run("DELETE FROM classes WHERE id=?", c["id"])
    sysconf.audit(request, "class_delete", c["name"])
    return ok()


@auth.require("admin")
async def class_students_list(request: Request):
    c = _own_class(request, pint(request))
    rows = class_students(c["id"])
    for r in rows:
        r["parent_list"] = db.q("""SELECT u.id, u.name, u.phone, p.relation FROM parent_links p JOIN users u ON u.id=p.parent_id
                                   WHERE p.student_id=?""", r["id"])
    return ok(rows)


@auth.require("admin")
async def class_students_import(request: Request):
    c = _own_class(request, pint(request))
    b = await body(request)
    return ok(import_students(c["school_id"], c["id"], b.get("text", "")))


# ---------------------------------------------------------------- 教师
@auth.require("admin")
async def teachers_list(request: Request):
    rows = db.q("SELECT id, role, login, name, phone, status, created_at FROM users WHERE school_id=? AND role IN ('teacher','admin') ORDER BY role, id",
                _sid(request))
    for r in rows:
        r["classes"] = db.q("""SELECT c.id, c.name, ct.subject FROM class_teachers ct JOIN classes c ON c.id=ct.class_id
                               WHERE ct.user_id=?""", r["id"])
        r["exams"] = db.one("SELECT COUNT(*) AS n FROM exams WHERE owner_id=?", r["id"])["n"]
    return ok(rows)


@auth.require("admin")
async def teachers_patch(request: Request):
    tid = pint(request)
    t = db.one("SELECT * FROM users WHERE id=? AND school_id=? AND role='teacher'", tid, _sid(request))
    if not t:
        raise LookupError("教师不存在")
    b = await body(request)
    if b.get("status") in ("active", "disabled"):
        db.update("users", "id=?", (tid,), status=b["status"])
    if isinstance(b.get("classes"), list):
        with db.tx():
            db.run("DELETE FROM class_teachers WHERE user_id=?", tid)
            for it in b["classes"]:
                c = db.one("SELECT id FROM classes WHERE id=? AND school_id=?", int(it.get("class_id", 0)), _sid(request))
                if c:
                    db.insert("class_teachers", class_id=c["id"], user_id=tid, subject=str(it.get("subject", "")))
    sysconf.audit(request, "teacher_update", t["name"], ("状态：" + b["status"]) if b.get("status") else "调整任教班级")
    return ok()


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


@auth.require("admin")
async def student_patch(request: Request):
    st = db.one("SELECT * FROM students WHERE id=? AND school_id=?", pint(request), _sid(request))
    if not st:
        raise LookupError("学生不存在")
    b = await body(request)
    fields = {}
    if "class_id" in b:
        fields["class_id"] = _own_class(request, int(b["class_id"]))["id"]
    if str(b.get("name", "")).strip():
        fields["name"] = b["name"].strip()
    if b.get("reset_bind_code"):
        fields["bind_code"] = auth.new_code(8, "students", "bind_code")
    db.update("students", "id=?", (st["id"],), **fields)
    if "name" in fields and st["user_id"]:
        db.update("users", "id=?", (st["user_id"],), name=fields["name"])
    return ok()


@auth.require("admin")
async def unlink_parent(request: Request):
    b = await body(request)
    st = db.one("SELECT id FROM students WHERE id=? AND school_id=?", int(b.get("student_id", 0)), _sid(request))
    if not st:
        raise LookupError("学生不存在")
    db.run("DELETE FROM parent_links WHERE student_id=? AND parent_id=?", st["id"], int(b.get("parent_id", 0)))
    sysconf.audit(request, "parent_unlink", f'学生 {st["id"]} / 家长 {b.get("parent_id")}')
    return ok()


routes = [
    Route("/api/school/overview", overview),
    Route("/api/school/teacher-code/reset", reset_teacher_code, methods=["POST"]),
    Route("/api/school/classes", classes_list), Route("/api/school/classes", classes_create, methods=["POST"]),
    Route("/api/school/classes/{id:int}", classes_patch, methods=["PATCH"]),
    Route("/api/school/classes/{id:int}", classes_delete, methods=["DELETE"]),
    Route("/api/school/classes/{id:int}/students", class_students_list),
    Route("/api/school/classes/{id:int}/students/import", class_students_import, methods=["POST"]),
    Route("/api/school/teachers", teachers_list),
    Route("/api/school/teachers/{id:int}", teachers_patch, methods=["PATCH"]),
    Route("/api/school/users/{id:int}/password", reset_password, methods=["POST"]),
    Route("/api/school/students/{id:int}", student_patch, methods=["PATCH"]),
    Route("/api/school/parent-links/delete", unlink_parent, methods=["POST"]),
]
