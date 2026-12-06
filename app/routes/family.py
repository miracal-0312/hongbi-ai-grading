"""学生端与家长端。学生只能看自己；家长只能看已绑定的孩子；两者都只能看到老师已发布的成绩。"""
from __future__ import annotations

from starlette.requests import Request
from starlette.routing import Route

from .. import auth, db, stats
from .common import body, me, ok, pint


@auth.require("student")
async def student_home(request: Request):
    u = me(request)
    sid = auth.student_id_of(u["id"])
    if not sid:
        raise LookupError("没有找到你的学生档案，请联系老师")
    prof = stats.student_profile(sid, published_only=True)
    st = db.one("SELECT bind_code FROM students WHERE id=?", sid)
    prof["bind_code"] = st["bind_code"]
    prof["parents"] = db.q("""SELECT u.name, p.relation FROM parent_links p JOIN users u ON u.id=p.parent_id
                              WHERE p.student_id=?""", sid)
    return ok(prof)


@auth.require("parent")
async def children(request: Request):
    rows = db.q("""SELECT s.id, s.name, s.student_no, c.name AS class_name, sc.name AS school_name, p.relation FROM parent_links p
                   JOIN students s ON s.id=p.student_id LEFT JOIN classes c ON c.id=s.class_id LEFT JOIN schools sc ON sc.id=s.school_id
                   WHERE p.parent_id=? ORDER BY p.created_at""", me(request)["id"])
    for r in rows:
        last = db.one("""SELECT x.total, x.max_total, e.title FROM submissions x JOIN exams e ON e.id=x.exam_id
                         WHERE x.student_id=? AND x.published=1 AND x.status='done' ORDER BY x.id DESC LIMIT 1""", r["id"])
        r["latest"] = last
    return ok(rows)


@auth.require("parent")
async def bind_child(request: Request):
    u = me(request)
    b = await body(request)
    st = db.one("""SELECT s.*, c.name AS class_name FROM students s LEFT JOIN classes c ON c.id=s.class_id
                   WHERE s.bind_code=?""", str(b.get("code", "")).strip().upper())
    if not st:
        raise ValueError("绑定码不正确。绑定码在孩子的学生端“家长绑定”页，也可以向老师索取")
    if db.one("SELECT 1 AS x FROM parent_links WHERE parent_id=? AND student_id=?", u["id"], st["id"]):
        raise ValueError(f"已经绑定过 {st['name']}")
    if db.one("SELECT COUNT(*) AS n FROM parent_links WHERE parent_id=?", u["id"])["n"] >= 10:
        raise ValueError("一个家长账号最多绑定 10 个孩子")
    db.insert("parent_links", parent_id=u["id"], student_id=st["id"], relation=str(b.get("relation") or "家长")[:10], created_at=db.now())
    return ok({"student": {"id": st["id"], "name": st["name"], "class_name": st["class_name"]}})


@auth.require("parent")
async def unbind_child(request: Request):
    db.run("DELETE FROM parent_links WHERE parent_id=? AND student_id=?", me(request)["id"], pint(request))
    return ok()


routes = [
    Route("/api/student/home", student_home),
    Route("/api/parent/children", children),
    Route("/api/parent/bind", bind_child, methods=["POST"]),
    Route("/api/parent/children/{id:int}", unbind_child, methods=["DELETE"]),
]
