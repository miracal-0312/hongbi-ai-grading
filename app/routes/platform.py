"""平台管理员：学校开通与管理、大模型配置、全平台概览。学校管理员可查看本校模型用量。"""
from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.routing import Route

from .. import auth, db
from ..ai import gateway as gw
from .common import body, me, ok, pint


@auth.require("super")
async def overview(request: Request):
    since = db.now() - 30 * 86400
    roles = {r["role"]: r["n"] for r in db.q("SELECT role, COUNT(*) AS n FROM users GROUP BY role")}
    calls = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(cost),0) AS cost FROM llm_calls WHERE ts>=? AND task!='test'", since)
    return ok({
        "schools": db.one("SELECT COUNT(*) AS n FROM schools")["n"],
        "users": roles,
        "students": db.one("SELECT COUNT(*) AS n FROM students")["n"],
        "exams": db.one("SELECT COUNT(*) AS n FROM exams")["n"],
        "graded": db.one("SELECT COUNT(*) AS n FROM submissions WHERE status='done'")["n"],
        "calls_30d": calls["n"], "cost_30d": round(calls["cost"] or 0, 2),
    })


@auth.require("super")
async def schools_list(request: Request):
    rows = db.q("""SELECT sc.*,
        (SELECT COUNT(*) FROM classes c WHERE c.school_id=sc.id) AS classes,
        (SELECT COUNT(*) FROM users u WHERE u.school_id=sc.id AND u.role='teacher') AS teachers,
        (SELECT COUNT(*) FROM students s WHERE s.school_id=sc.id) AS students,
        (SELECT COUNT(*) FROM exams e WHERE e.school_id=sc.id) AS exams
        FROM schools sc ORDER BY sc.id DESC""")
    for r in rows:
        r["admins"] = db.q("SELECT id, login, name, status FROM users WHERE school_id=? AND role='admin'", r["id"])
    return ok(rows)


@auth.require("super")
async def schools_create(request: Request):
    b = await body(request)
    name = str(b.get("name", "")).strip()
    if not name:
        raise ValueError("请填写学校名称")
    with db.tx():
        sid = db.insert("schools", name=name, teacher_code=auth.new_code(6, "schools", "teacher_code"), created_at=db.now())
        auth.create_user("admin", b.get("admin_login"), b.get("admin_password"), b.get("admin_name") or f"{name}管理员", sid)
    return ok({"id": sid})


@auth.require("super")
async def schools_patch(request: Request):
    sid = pint(request)
    b = await body(request)
    if not db.one("SELECT id FROM schools WHERE id=?", sid):
        raise LookupError("学校不存在")
    fields = {}
    if str(b.get("name", "")).strip():
        fields["name"] = b["name"].strip()
    if b.get("status") in ("active", "disabled"):
        fields["status"] = b["status"]
    if b.get("reset_teacher_code"):
        fields["teacher_code"] = auth.new_code(6, "schools", "teacher_code")
    db.update("schools", "id=?", (sid,), **fields)
    return ok()


@auth.require("super")
async def school_add_admin(request: Request):
    sid = pint(request)
    b = await body(request)
    if not db.one("SELECT id FROM schools WHERE id=?", sid):
        raise LookupError("学校不存在")
    auth.create_user("admin", b.get("login"), b.get("password"), b.get("name"), sid)
    return ok()


@auth.require("super")
async def demo_create(request: Request):
    from ..demo_data import create_demo

    return ok(await run_in_threadpool(create_demo))


# ---------------------------------------------------------------- 模型
@auth.require("super")
async def models_get(request: Request):
    return ok(gw.gateway.describe())


@auth.require("super")
async def models_test(request: Request):
    b = await body(request)
    return ok(await run_in_threadpool(gw.gateway.test, str(b.get("name", "")), bool(b.get("image", True))))


@auth.require("super")
async def models_reload(request: Request):
    g = await run_in_threadpool(gw.reload)
    return ok({"models": len(g.models), "source": g.source})


@auth.require("super", "admin")
async def models_usage(request: Request):
    u = me(request)
    since = db.now() - 86400 * int(request.query_params.get("days", 30))
    cond, args = ("AND school_id=?", [u["school_id"]]) if u["role"] == "admin" else ("", [])
    rows = db.q(f"""SELECT model_name, task, COUNT(*) AS calls, SUM(ok) AS ok_calls, AVG(latency_ms) AS avg_ms,
                   SUM(input_tokens) AS tin, SUM(output_tokens) AS tout, SUM(cost) AS cost
                   FROM llm_calls WHERE ts>=? AND task!='test' {cond} GROUP BY model_name, task ORDER BY calls DESC""", since, *args)
    by_school = []
    if u["role"] == "super":
        by_school = db.q("""SELECT COALESCE(s.name, '未归属') AS school, COUNT(*) AS calls, SUM(l.cost) AS cost FROM llm_calls l
                            LEFT JOIN schools s ON s.id=l.school_id WHERE l.ts>=? AND l.task!='test' GROUP BY l.school_id ORDER BY calls DESC""", since)
    errors = db.q(f"SELECT ts, model_name, task, error FROM llm_calls WHERE ok=0 AND ts>=? {cond} ORDER BY id DESC LIMIT 20", since, *args)
    return ok({"rows": rows, "errors": errors, "by_school": by_school})


routes = [
    Route("/api/platform/overview", overview),
    Route("/api/platform/schools", schools_list), Route("/api/platform/schools", schools_create, methods=["POST"]),
    Route("/api/platform/schools/{id:int}", schools_patch, methods=["PATCH"]),
    Route("/api/platform/schools/{id:int}/admins", school_add_admin, methods=["POST"]),
    Route("/api/platform/demo", demo_create, methods=["POST"]),
    Route("/api/models", models_get), Route("/api/models/test", models_test, methods=["POST"]),
    Route("/api/models/reload", models_reload, methods=["POST"]), Route("/api/models/usage", models_usage),
]
