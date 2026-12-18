"""学生端与家长端。学生只能看自己；家长只能看已绑定的孩子；两者都只能看到老师已发布的成绩。"""
from __future__ import annotations

from starlette.requests import Request
from starlette.routing import Route

from .. import auth, campus, db, people, stats, sysconf
from .common import body, me, ok, pint

MAX_PARENTS_PER_STUDENT = 6


def _mask_phone(phone: str | None) -> str:
    p = str(phone or "").strip()
    return p[:3] + "****" + p[-4:] if len(p) >= 7 else p


@auth.require("student")
async def student_home(request: Request):
    u = me(request)
    sid = auth.student_id_of(u["id"])
    if not sid:
        raise LookupError("没有找到你的学生档案，请联系老师")
    term_id = int(request.query_params["term_id"]) if request.query_params.get("term_id") else None
    prof = stats.student_profile(sid, published_only=True, term_id=term_id)
    campus.apply_family_policy(prof, u["school_id"], sid)
    st = db.one("SELECT bind_code FROM students WHERE id=?", sid)
    prof["bind_code"] = st["bind_code"]
    prof["terms"] = campus.list_terms(u["school_id"]) if u.get("school_id") else []
    parents = db.q("""SELECT u.name, u.phone, p.relation, p.created_at FROM parent_links p JOIN users u ON u.id=p.parent_id
                      WHERE p.student_id=? ORDER BY p.created_at""", sid)
    for p in parents:
        p["phone"] = _mask_phone(p.get("phone"))
    prof["parents"] = parents
    prof["max_parents"] = MAX_PARENTS_PER_STUDENT
    return ok(prof)


@auth.require("student")
async def student_reset_bind_code(request: Request):
    """学生自助重置自己的家长绑定码（S-3）。"""
    sid = auth.student_id_of(me(request)["id"])
    if not sid:
        raise LookupError("没有找到你的学生档案")
    code = auth.new_code(8, "students", "bind_code")
    db.update("students", "id=?", (sid,), bind_code=code)
    return ok({"bind_code": code})


@auth.require("student")
async def student_wrong_mastery(request: Request):
    """学生标记错题为已掌握或待复习（S-4）。"""
    sid = auth.student_id_of(me(request)["id"])
    if not sid:
        raise LookupError("没有找到你的学生档案")
    item_id = pint(request)
    row = db.one("""SELECT i.id FROM items i JOIN submissions s ON s.id=i.submission_id
                    WHERE i.id=? AND s.student_id=? AND s.published=1""", item_id, sid)
    if not row:
        raise LookupError("错题不存在或无权限操作")
    b = await body(request)
    mastered = 1 if b.get("mastered", True) else 0
    now = db.now()
    if db.one("SELECT 1 AS x FROM wrong_mastery WHERE student_id=? AND item_id=?", sid, item_id):
        db.run("UPDATE wrong_mastery SET mastered=?, updated_at=? WHERE student_id=? AND item_id=?", mastered, now, sid, item_id)
    else:
        db.insert("wrong_mastery", student_id=sid, item_id=item_id, mastered=mastered, updated_at=now)
    return ok({"item_id": item_id, "mastered": bool(mastered)})


@auth.require("parent")
async def children(request: Request):
    rows = db.q("""SELECT s.id, s.name, s.student_no, c.name AS class_name, sc.name AS school_name, p.relation, p.created_at, p.is_primary
                   FROM parent_links p
                   JOIN students s ON s.id=p.student_id
                   LEFT JOIN classes c ON c.id=s.class_id
                   JOIN schools sc ON sc.id=s.school_id AND sc.status='active'
                   WHERE p.parent_id=? AND COALESCE(s.archived_at,0)=0 ORDER BY p.created_at""", me(request)["id"])
    for r in rows:
        last = db.one("""SELECT x.id AS submission_id, x.total, x.max_total, x.created_at, x.parent_ack_at, e.title, e.subject
                         FROM submissions x JOIN exams e ON e.id=x.exam_id
                         WHERE x.student_id=? AND x.published=1 AND x.status='done' ORDER BY x.id DESC LIMIT 1""", r["id"])
        r["latest"] = last
        r["unacked"] = db.one("""SELECT COUNT(*) AS n FROM submissions
                                 WHERE student_id=? AND published=1 AND status='done' AND COALESCE(parent_ack_at,0)=0""", r["id"])["n"]
    return ok(rows)


@auth.require("parent")
async def bind_child(request: Request):
    u = me(request)
    ip = sysconf.client_ip(request)
    if sysconf.rate_limited("bind_fail", f"u:{u['id']}", 10) or sysconf.rate_limited("bind_fail", f"ip:{ip}", 20):
        return auth.err(429, "绑定尝试次数过多，请 5 分钟后再试")
    b = await body(request)
    st = db.one("""SELECT s.*, c.name AS class_name FROM students s LEFT JOIN classes c ON c.id=s.class_id
                   WHERE s.bind_code=?""", str(b.get("code", "")).strip().upper())
    if not st:
        sysconf.record_rate("bind_fail", f"u:{u['id']}")
        sysconf.record_rate("bind_fail", f"ip:{ip}")
        raise ValueError("绑定码不正确。绑定码在孩子的学生端“家长绑定”页，也可以向老师索取")
    if not auth.school_active(st["school_id"]):
        raise ValueError("孩子所在学校已停用，暂不能绑定")
    if db.one("SELECT 1 AS x FROM parent_links WHERE parent_id=? AND student_id=?", u["id"], st["id"]):
        raise ValueError(f"已经绑定过 {st['name']}")
    if db.one("SELECT COUNT(*) AS n FROM parent_links WHERE parent_id=?", u["id"])["n"] >= 10:
        raise ValueError("一个家长账号最多绑定 10 个孩子")
    if db.one("SELECT COUNT(*) AS n FROM parent_links WHERE student_id=?", st["id"])["n"] >= MAX_PARENTS_PER_STUDENT:
        raise ValueError(f"该学生已达到最大绑定家长数上限（{MAX_PARENTS_PER_STUDENT}人），请联系班主任")
    people.link_parent(u["id"], st["id"], str(b.get("relation") or "家长"), "code")
    # 绑定码用后即换：同一个码不能再被别人使用；孩子和班主任能在系统里看到新码和已绑定的家长
    db.update("students", "id=?", (st["id"],), bind_code=auth.new_code(8, "students", "bind_code"))
    sysconf.audit(request, "parent_bind", f'{st["name"]} ↔ {u["name"]}', st.get("class_name") or "", school_id=st["school_id"])
    return ok({"student": {"id": st["id"], "name": st["name"], "class_name": st["class_name"]}})


@auth.require("parent")
async def update_child_relation(request: Request):
    """修改与已绑定孩子的关系，无需先解绑（P-5）。"""
    u = me(request)
    sid = pint(request)
    auth.check_student(u, sid)
    b = await body(request)
    rel = str(b.get("relation") or "").strip()[:10]
    if b.get("is_primary"):              # 家长可以把自己设为主联系人
        people.set_primary(sid, u["id"])
        if not rel:
            return ok({"student_id": sid, "is_primary": True})
    if not rel:
        raise ValueError("请填写与孩子的关系")
    db.run("UPDATE parent_links SET relation=? WHERE parent_id=? AND student_id=?", rel, u["id"], sid)
    return ok({"student_id": sid, "relation": rel})


@auth.require("parent")
async def unbind_child(request: Request):
    from .. import archive
    u = me(request)
    sid = pint(request)
    st = db.one("SELECT id, name, student_no, school_id FROM students WHERE id=?", sid)
    people.unlink_parent(u["id"], sid)
    archive.invalidate_student_packs(sid, user_id=u["id"])
    if st:
        sysconf.audit(request, "parent_unbind", f"{st['name']}（{st['student_no']}）", "家长解除监护绑定", school_id=st["school_id"])
    return ok()


@auth.require("parent")
async def parent_ack_submission(request: Request):
    """家长已阅电子签字确认（P-3），回传给教师端查看。"""
    u = me(request)
    sub = auth.check_submission_view(u, pint(request))
    link = db.one("SELECT relation FROM parent_links WHERE parent_id=? AND student_id=?", u["id"], sub["student_id"])
    rel = (link["relation"] if link else "家长") or "家长"
    b = {}
    try:
        b = await body(request)
    except ValueError:
        pass
    note = str(b.get("note") or "").strip()[:200]
    now = db.now()
    by = f"{u['name']}（{rel}）"
    db.update("submissions", "id=?", (sub["id"],), parent_ack_at=now, parent_ack_by=by, parent_ack_note=note)
    ex = db.one("SELECT id, title, owner_id, school_id FROM exams WHERE id=?", sub["exam_id"])
    st = db.one("SELECT name FROM students WHERE id=?", sub["student_id"])
    if ex and ex.get("owner_id"):
        campus.notify(
            ex["owner_id"], "parent_ack", f"家长已阅签字：{(st or {}).get('name', '')} · {ex['title']}",
            f"{by} 已查阅并签字{'：' + note if note else ''}", f"#/sub/{sub['id']}", ex.get("school_id"),
        )
    return ok({"parent_ack_at": now, "parent_ack_by": by, "parent_ack_note": note})


# ---------------------------------------------------------------- 个人数据下载包（v1.1 T10）
def _pack_student(u: dict, b: dict) -> int:
    if u["role"] == "student":
        sid = auth.student_id_of(u["id"])
        if not sid:
            raise LookupError("没有学生档案")
        auth.check_student(u, sid)
        return sid
    sid = int(b.get("student_id") or 0)
    if sid not in auth.child_ids(u["id"]):
        raise PermissionError("只能下载自己孩子的数据")
    auth.check_student(u, sid)
    return sid


def _can_access_export(u: dict, student_id: int) -> bool:
    try:
        auth.check_student(u, student_id)
        return True
    except (PermissionError, LookupError):
        return False


@auth.require("student", "parent")
async def export_request(request: Request):
    from .. import archive
    u = me(request)
    b = await body(request)
    sid = _pack_student(u, b)
    jid = archive.request_pack(u, sid)
    st = db.one("SELECT name, student_no, school_id FROM students WHERE id=?", sid)
    sysconf.audit(request, "export_request", f"{st['name']}（{st['student_no']}）", school_id=st["school_id"])
    return ok({"id": jid})


@auth.require("student", "parent")
async def export_list(request: Request):
    u = me(request)
    rows = db.q("SELECT j.id, j.student_id, j.status, j.created_at, j.done_at, j.expires_at, j.size, j.token, j.error, s.name AS student_name "
                "FROM export_jobs j LEFT JOIN students s ON s.id=j.student_id WHERE j.user_id=? ORDER BY j.id DESC LIMIT 10", u["id"])
    out = []
    for r in rows:
        if not _can_access_export(u, r["student_id"]):
            continue
        if r["status"] != "done":
            r.pop("token", None)
        out.append(r)
    return ok(out)


@auth.require("student", "parent")
async def export_download(request: Request):
    import hmac
    from starlette.responses import FileResponse
    u = me(request)
    j = db.one("SELECT * FROM export_jobs WHERE id=? AND user_id=?", pint(request), u["id"])
    if not j or j["status"] != "done" or not j["file"]:
        raise LookupError("下载包不存在或已过期")
    auth.check_student(u, j["student_id"])
    if (j["expires_at"] or 0) < db.now():
        raise LookupError("下载链接已过期，请重新生成")
    if not hmac.compare_digest(str(request.query_params.get("token") or ""), str(j["token"] or "")):
        raise PermissionError("下载链接无效")
    st = db.one("SELECT name, student_no, school_id FROM students WHERE id=?", j["student_id"]) or {}
    sysconf.audit(request, "export_download", f"{st.get('name', '')}（{st.get('student_no', '')}）", school_id=st.get("school_id"))
    return FileResponse(db.file_abs(j["file"]), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="personal_data_{j["student_id"]}.zip"'})


routes = [
    Route("/api/exports", export_list), Route("/api/exports", export_request, methods=["POST"]),
    Route("/api/exports/{id:int}/download", export_download),
    Route("/api/student/home", student_home),
    Route("/api/student/bind-code/reset", student_reset_bind_code, methods=["POST"]),
    Route("/api/student/wrong/{id:int}/mastery", student_wrong_mastery, methods=["POST"]),
    Route("/api/parent/children", children),
    Route("/api/parent/bind", bind_child, methods=["POST"]),
    Route("/api/parent/children/{id:int}", update_child_relation, methods=["PATCH"]),
    Route("/api/parent/children/{id:int}", unbind_child, methods=["DELETE"]),
    Route("/api/parent/submissions/{id:int}/ack", parent_ack_submission, methods=["POST"]),
]
