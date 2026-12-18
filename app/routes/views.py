"""成绩查看回执（v1.1 T22）：班主任查看本班每场考试的学生已读、家长已读、家长签字，一键提醒未查看的学生和家长。"""
from __future__ import annotations

import time

from starlette.requests import Request
from starlette.routing import Route

from .. import auth, campus, db, sysconf
from .common import body, me, ok, pint


def _check(u: dict, class_id: int) -> dict:
    c = auth.check_class(u, class_id)
    if not auth.is_class_manager(u, class_id):
        raise PermissionError("只有班主任、年级主任及以上可以查看成绩查看情况")
    return c


def _rows(class_id: int, exam_id: int) -> list[dict]:
    return db.q("""SELECT st.id AS student_id, st.name, st.student_no, st.user_id, s.id AS submission_id, s.published,
                          COALESCE(s.student_read_at,0) AS student_read_at, COALESCE(s.parent_read_at,0) AS parent_read_at,
                          COALESCE(s.parent_ack_at,0) AS parent_ack_at, s.parent_ack_by,
                          (SELECT COUNT(*) FROM parent_links pl WHERE pl.student_id=st.id) AS parents
                   FROM students st LEFT JOIN submissions s ON s.student_id=st.id AND s.exam_id=? AND s.status='done'
                        AND s.id=(SELECT MAX(id) FROM submissions x WHERE x.student_id=st.id AND x.exam_id=? AND x.status='done')
                   WHERE st.class_id=? AND COALESCE(st.enroll_status,'active')='active' AND COALESCE(st.archived_at,0)=0 ORDER BY st.student_no""", exam_id, exam_id, class_id)


@auth.require("teacher", "admin")
async def class_score_views(request: Request):
    u = me(request)
    cid = pint(request)
    c = _check(u, cid)
    exams = db.q("""SELECT e.id, e.title, e.subject, e.created_at FROM exams e
                    WHERE e.school_id=? AND EXISTS (SELECT 1 FROM submissions s JOIN students st ON st.id=s.student_id
                        WHERE s.exam_id=e.id AND s.published=1 AND COALESCE(s.class_id_snapshot, st.class_id)=?)
                    ORDER BY e.created_at DESC LIMIT 60""", c["school_id"], cid)
    eid = int(request.query_params.get("exam_id") or (exams[0]["id"] if exams else 0))
    rows = _rows(cid, eid) if eid else []
    pub = [r for r in rows if r["published"]]
    today = time.strftime("%Y-%m-%d")
    sent = db.one("SELECT sent_at, n FROM score_view_reminders WHERE exam_id=? AND class_id=? AND day=?", eid, cid, today) if eid else None
    return ok({"class": {"id": c["id"], "name": c["name"]}, "exams": exams, "exam_id": eid, "rows": rows,
               "summary": {"published": len(pub), "student_read": sum(1 for r in pub if r["student_read_at"]),
                           "parent_read": sum(1 for r in pub if r["parent_read_at"]), "parent_ack": sum(1 for r in pub if r["parent_ack_at"])},
               "reminded_today": sent})


@auth.require("teacher", "admin")
async def class_score_views_remind(request: Request):
    """给未查看的学生和家长发站内提醒；同一场考试、同一个班每天最多提醒一次。"""
    u = me(request)
    cid = pint(request)
    c = _check(u, cid)
    b = await body(request)
    eid = int(b.get("exam_id") or 0)
    e = db.one("SELECT id, title, school_id FROM exams WHERE id=? AND school_id=?", eid, c["school_id"])
    if not e:
        raise LookupError("考试不存在")
    today = time.strftime("%Y-%m-%d")
    if db.one("SELECT id FROM score_view_reminders WHERE exam_id=? AND class_id=? AND day=?", eid, cid, today):
        raise ValueError("今天已经提醒过这场考试，明天再提醒")
    n = 0
    for r in _rows(cid, eid):
        if not r["published"]:
            continue
        if not r["student_read_at"] and r["user_id"]:
            campus.notify(r["user_id"], "score_remind", f"请查看成绩：{e['title']}", "老师提醒你查看这场考试的成绩和批改试卷。",
                          f"#/paper/{r['submission_id']}", e["school_id"])
            n += 1
        if not r["parent_read_at"]:
            pids = [p["parent_id"] for p in db.q("SELECT parent_id FROM parent_links WHERE student_id=?", r["student_id"])]
            if pids:
                campus.notify(pids, "score_remind", f"请查看 {r['name']} 的成绩：{e['title']}", "班主任提醒您查看孩子这场考试的成绩。",
                              f"#/kpaper/{r['student_id']}/{r['submission_id']}", e["school_id"])
                n += len(pids)
    db.insert("score_view_reminders", exam_id=eid, class_id=cid, sent_by=u["id"], day=today, sent_at=db.now(), n=n)
    sysconf.audit(request, "score_remind", f"{c['name']} · {e['title']}", f"提醒 {n} 人")
    return ok({"sent": n})


routes = [
    Route("/api/classes/{id:int}/score-views", class_score_views),
    Route("/api/classes/{id:int}/score-views/remind", class_score_views_remind, methods=["POST"]),
]
