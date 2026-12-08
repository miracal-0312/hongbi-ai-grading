"""阅卷协作接口：进度看板、按份数分配（v1.1 T19）、问题卷（v1.1 T20）。"""
from __future__ import annotations

from starlette.requests import Request
from starlette.routing import Route

from .. import auth, campus, db, gradework, sysconf
from .common import body, me, ok, pint


def _is_owner(u: dict, e: dict) -> bool:
    return (not u.get("acting_super")) and e["owner_id"] == u["id"] and auth.staff_capabilities(u)["can_teach"]


def _can_view_all(u: dict, e: dict) -> bool:
    try:
        auth.check_exam(u, e["id"])
        return True
    except PermissionError:
        return False


@auth.require("teacher", "admin")
async def progress(request: Request):
    """进度看板：出卷人和有查看权限的人（校长、学部负责人、年级主任等，只读）看整场；协批老师只看自己的任务。"""
    u = me(request)
    e = auth.check_exam_for_grading(u, pint(request))
    owner = _is_owner(u, e)
    grader = campus.is_exam_grader(u, e)
    whole = owner or (not grader and _can_view_all(u, e))      # 协批老师只看自己的任务
    if not whole and not grader:
        raise PermissionError("没有权限查看这场考试的阅卷进度")
    data = gradework.progress(e, None if whole else u["id"])
    can_assign = auth.can_assign_grading(u, e)
    data.update(scope="all" if whole else "mine", can_assign=can_assign, can_reassign=auth.is_subject_lead_for(u, e))
    if can_assign:
        data["teachers"] = db.q("""SELECT id, name FROM users WHERE school_id=? AND status='active' AND (role='teacher' OR can_teach=1)
                                  ORDER BY id=? DESC, name""", e["school_id"], e["owner_id"])
    return ok(data)


@auth.require("teacher", "admin")
async def assign(request: Request):
    """按份数平均分配一道题：{qno, grader_ids, reassign}。

    每份答卷只能分配一次：普通分配只分配还没分配过的答卷；reassign=true 是学科组长重新分配（已打分的保持原归属）。
    """
    u = me(request)
    b = await body(request)
    reassign = bool(b.get("reassign"))
    e = auth.check_reassign(u, pint(request)) if reassign else auth.check_assign(u, pint(request))
    qno = str(b.get("qno") or "").strip()
    if not db.one("SELECT qno FROM questions WHERE exam_id=? AND qno=?", e["id"], qno):
        raise ValueError("题号不存在")
    res = gradework.distribute(e, qno, b.get("grader_ids") or [], u["id"], reassign=reassign)
    names = {r["id"]: r["name"] for r in db.q("SELECT id, name FROM users WHERE school_id=?", e["school_id"])}
    sysconf.audit(request, "grading_reassign" if reassign else "grading_assign", f"{e['title']} 第{qno}题",
                  ("学科组长重新分配：" if reassign else "") + "；".join(f"{names.get(g, g)} {n} 份" for g, n in res.items()))
    for g, n in res.items():
        if g != u["id"] and n:
            campus.notify(g, "grading_task", f"阅卷任务：{e['title']} 第 {qno} 题", f"分给你 {n} 份答卷，请在“阅卷任务”里打分。",
                          f"#/exam/{e['id']}/qgrade", e["school_id"])
    return ok({"assigned": {str(k): v for k, v in res.items()}, "reassign": reassign})


@auth.require("teacher", "admin")
async def reclaim(request: Request):
    """学科组长收回某位老师没完成的部分，平均分给其他老师：{qno, from_id, to_ids}。"""
    u = me(request)
    e = auth.check_reassign(u, pint(request))
    b = await body(request)
    qno = str(b.get("qno") or "").strip()
    res = gradework.reclaim(e, qno, int(b.get("from_id") or 0), b.get("to_ids") or [], u["id"])
    sysconf.audit(request, "grading_reclaim", f"{e['title']} 第{qno}题", f"学科组长收回 {res['moved']} 份未完成的答卷，已打分的 {res['kept']} 份保留")
    for g, n in (res.get("to") or {}).items():
        if n and int(g) != u["id"]:
            campus.notify(int(g), "grading_task", f"阅卷任务：{e['title']} 第 {qno} 题", f"学科组长改派给你 {n} 份答卷。",
                          f"#/exam/{e['id']}/qgrade", e["school_id"])
    return ok(res)


@auth.require("teacher", "admin")
async def unassign(request: Request):
    """学科组长取消一道题的按份数分配（已打的分数不受影响）。"""
    u = me(request)
    e = auth.check_reassign(u, pint(request))
    qno = request.query_params.get("qno") or ""
    n = gradework.clear(e["id"], qno)
    sysconf.audit(request, "grading_reassign", f"{e['title']} 第{qno}题", f"学科组长取消按份数分配（{n} 份）")
    return ok({"cleared": n})


# ---------------------------------------------------------------- 问题卷
@auth.require("teacher", "admin")
async def problems_list(request: Request):
    u = me(request)
    e = auth.check_exam_for_grading(u, pint(request))
    status = request.query_params.get("status") or None
    owner = _is_owner(u, e)
    grader = campus.is_exam_grader(u, e)
    if owner or (not grader and _can_view_all(u, e)):
        rows = gradework.list_problems(e["id"], status)
        if not owner:
            vis = auth.exam_visible_class_ids(u, e)
            if vis is not None:
                allow = set(vis)
                sub_cls = {r["id"]: r["cid"] for r in db.q(
                    "SELECT s.id, COALESCE(s.class_id_snapshot, st.class_id) AS cid FROM submissions s LEFT JOIN students st ON st.id=s.student_id WHERE s.exam_id=?",
                    e["id"],
                )}
                rows = [r for r in rows if sub_cls.get(r["submission_id"]) in allow]
        return ok({"problems": rows, "can_handle": owner})
    rows = gradework.list_problems(e["id"], status, marked_by=u["id"])
    if e.get("blind_review"):
        for r in rows:
            r["student_name"] = "盲评隐藏"
            r["student_no"] = ""
    return ok({"problems": rows, "can_handle": False})


@auth.require("teacher")
async def problem_mark(request: Request):
    """阅卷老师（出卷人或协批老师）标记问题卷：{item_id, reason, note}。"""
    from .campus import _check_can_grade_item
    u = me(request)
    e = auth.check_exam_for_grading(u, pint(request))
    b = await body(request)
    it = db.one("SELECT * FROM items WHERE id=?", int(b.get("item_id") or 0))
    sub = db.one("SELECT * FROM submissions WHERE id=? AND exam_id=?", it["submission_id"], e["id"]) if it else None
    if not sub:
        raise LookupError("题目记录不存在")
    _check_can_grade_item(u, e, it, sub)
    pid = gradework.mark(e, it, str(b.get("reason") or ""), b.get("note") or "", u["id"])
    st = db.one("SELECT name, student_no FROM students WHERE id=?", sub["student_id"]) if sub.get("student_id") else None
    who = f"{st['name']}（{st['student_no']}）" if st else f"答卷 #{sub['id']}"
    reason = gradework.REASONS[b["reason"]]
    sysconf.audit(request, "problem_mark", f"{e['title']} 第{it['qno']}题 · {who}", reason + (f"：{b.get('note')}" if b.get("note") else ""))
    if e["owner_id"] != u["id"]:
        campus.notify(e["owner_id"], "problem_item", f"问题卷：{e['title']} 第 {it['qno']} 题", f"{u.get('name', '')}标记：{reason}。{str(b.get('note') or '')[:80]}",
                      f"#/exam/{e['id']}/subs", e["school_id"])
    return ok({"id": pid})


@auth.require("teacher")
async def problem_resolve(request: Request):
    """出卷人处理问题卷：{action: reupload / graded / closed, note}。"""
    u = me(request)
    p = db.one("SELECT * FROM problem_items WHERE id=?", pint(request))
    if not p:
        raise LookupError("问题卷不存在")
    e = auth.check_exam(u, p["exam_id"], write=True)
    if p["status"] != "open":
        raise ValueError("这个问题卷已经处理过了")
    b = await body(request)
    gradework.resolve(p, str(b.get("action") or ""), b.get("note") or "", u["id"])
    sysconf.audit(request, "problem_resolve", f"{e['title']} 第{p['qno']}题", gradework.ACTIONS[b["action"]] + (f"：{b.get('note')}" if b.get("note") else ""))
    if p["marked_by"] and p["marked_by"] != u["id"]:
        campus.notify(p["marked_by"], "problem_item", f"问题卷已处理：{e['title']} 第 {p['qno']} 题", gradework.ACTIONS[b["action"]],
                      f"#/exam/{e['id']}/qgrade", e["school_id"])
    return ok()


# ---------------------------------------------------------------- 我的阅卷任务（入口页）
def _my_pending(u: dict, e: dict) -> dict:
    """这位老师在这场考试里需要打分 / 复核的题数，按题号汇总。"""
    owner = _is_owner(u, e)
    if not owner and not campus.is_exam_grader(u, e):
        return {}
    qnos, cids = (None, None) if owner else campus.grader_filter(u, e)
    rows = db.q("""SELECT i.qno, i.submission_id, i.score, i.subjective, i.score_source, i.needs_review, i.reviewed, st.class_id
                   FROM items i JOIN submissions s ON s.id=i.submission_id LEFT JOIN students st ON st.id=s.student_id
                   WHERE s.exam_id=? AND s.status='done'""", e["id"])
    asg = {(r["qno"], r["submission_id"]): r["grader_id"] for r in db.q(
        "SELECT qno, submission_id, grader_id FROM grading_assignments WHERE exam_id=?", e["id"])}
    split = {q for q, _ in asg}
    out: dict = {}
    for it in rows:
        q = str(it["qno"])
        if qnos is not None and q not in qnos:
            continue
        if cids is not None and it["class_id"] not in cids:
            continue
        if q in split and not owner and asg.get((q, it["submission_id"])) != u["id"]:
            continue
        if gradework.item_done(it):
            continue
        x = out.setdefault(q, {"qno": q, "ungraded": 0, "review": 0})
        if it["subjective"] and it["score_source"] not in ("teacher", "ai_legacy"):
            x["ungraded"] += 1
        else:
            x["review"] += 1
    return out


@auth.require("teacher", "admin")
async def my_tasks(request: Request):
    """阅卷任务入口：我要打分的考试（出卷或被分配），以及我可以安排阅卷的考试（校长、学部负责人、年级主任）。"""
    u = me(request)
    if u.get("acting_super"):
        return ok({"mine": [], "manage": []})
    exams = db.q("""SELECT * FROM exams WHERE school_id=? AND (owner_id=? OR id IN (SELECT exam_id FROM exam_graders WHERE user_id=?))
                    ORDER BY created_at DESC LIMIT 60""", u["school_id"], u["id"], u["id"])
    mine = []
    for e in exams:
        pend = _my_pending(u, e)
        n_sub = db.one("SELECT COUNT(*) AS n FROM submissions WHERE exam_id=? AND status='done'", e["id"])["n"]
        mine.append({"id": e["id"], "title": e["title"], "subject": e.get("subject") or "", "role": "出卷人" if e["owner_id"] == u["id"] else "协批",
                     "submissions": n_sub, "ungraded": sum(x["ungraded"] for x in pend.values()), "review": sum(x["review"] for x in pend.values()),
                     "questions": sorted(pend.values(), key=lambda x: (len(x["qno"]), x["qno"])), "created_at": e["created_at"],
                     "can_assign": auth.can_assign_grading(u, e)})
    manage = []
    cap = auth.staff_capabilities(u)
    if cap["is_principal"] or cap["manage_divisions"] or cap["subject_lead_scopes"] or auth.grade_head_class_ids(u):
        own = {e["id"] for e in exams}
        for e in db.q("SELECT * FROM exams WHERE school_id=? ORDER BY created_at DESC LIMIT 200", u["school_id"]):
            if e["id"] in own or not auth.can_assign_grading(u, e):
                continue
            pg = gradework.progress(e)
            if not pg["total"]:
                continue
            owner = db.one("SELECT name FROM users WHERE id=?", e["owner_id"]) or {}
            manage.append({"id": e["id"], "title": e["title"], "subject": e.get("subject") or "", "owner": owner.get("name", ""),
                           "total": pg["total"], "done": pg["done"], "ungraded": pg["ungraded"], "problems": pg["problems"],
                           "created_at": e["created_at"]})
            if len(manage) >= 30:
                break
    return ok({"mine": mine, "manage": manage})


routes = [
    Route("/api/exams/{id:int}/progress", progress),
    Route("/api/grading/tasks", my_tasks),
    Route("/api/exams/{id:int}/assignments", assign, methods=["POST"]),
    Route("/api/exams/{id:int}/assignments", unassign, methods=["DELETE"]),
    Route("/api/exams/{id:int}/assignments/reclaim", reclaim, methods=["POST"]),
    Route("/api/exams/{id:int}/problems", problems_list),
    Route("/api/exams/{id:int}/problems", problem_mark, methods=["POST"]),
    Route("/api/problems/{id:int}/resolve", problem_resolve, methods=["POST"]),
]
