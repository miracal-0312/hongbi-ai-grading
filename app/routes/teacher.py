"""教师：任教班级、学生名单与绑定码、考试全流程（建卷、答题卡、批改、复核、发布、分析）。
学校管理员可以只读访问本校的考试和成绩。"""
from __future__ import annotations

import csv
import io

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from .. import auth, db, pipeline, stats, sysconf, worker
from ..vision import sheet as SH
from .common import body, class_students, import_students, me, ok, pint, save_uploads, store_pages


# ---------------------------------------------------------------- 班级
@auth.require("teacher")
async def my_classes(request: Request):
    u = me(request)
    rows = db.q("""SELECT c.*, ct.subject, (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id) AS students,
                   (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id AND s.user_id IS NOT NULL) AS registered
                   FROM class_teachers ct JOIN classes c ON c.id=ct.class_id WHERE ct.user_id=? ORDER BY c.grade, c.name""", u["id"])
    return ok(rows)


@auth.require("teacher")
async def join_class(request: Request):
    u = me(request)
    b = await body(request)
    c = db.one("SELECT * FROM classes WHERE invite_code=? AND school_id=?", str(b.get("code", "")).strip().upper(), u["school_id"])
    if not c:
        raise ValueError("班级邀请码不正确（只能加入本校班级）")
    if not db.one("SELECT 1 AS x FROM class_teachers WHERE class_id=? AND user_id=?", c["id"], u["id"]):
        db.insert("class_teachers", class_id=c["id"], user_id=u["id"], subject=str(b.get("subject", "")))
    return ok({"class": c["name"]})


@auth.require("teacher", "admin")
async def class_detail(request: Request):
    c = auth.check_class(me(request), pint(request))
    return ok({"class": c, "students": class_students(c["id"])})


@auth.require("teacher")
async def class_import(request: Request):
    c = auth.check_class(me(request), pint(request))
    b = await body(request)
    return ok(import_students(c["school_id"], c["id"], b.get("text", "")))


@auth.require("teacher", "admin")
async def reset_bind_code(request: Request):
    st = auth.check_student(me(request), pint(request))
    db.update("students", "id=?", (st["id"],), bind_code=auth.new_code(8, "students", "bind_code"))
    return ok()


@auth.require("teacher", "admin", "student", "parent")
async def student_profile(request: Request):
    u = me(request)
    st = auth.check_student(u, pint(request))
    return ok(stats.student_profile(st["id"], published_only=u["role"] in ("student", "parent")))


# ---------------------------------------------------------------- 考试
def _exam_scope(u: dict) -> tuple[str, list]:
    if u["role"] == "admin":
        return "e.school_id=?", [u["school_id"]]
    cids = auth.teacher_class_ids(u["id"])
    conds = ["e.owner_id=?"] + ["EXISTS (SELECT 1 FROM json_each(e.class_ids) j WHERE j.value=?)" for _ in cids]
    return f"e.school_id=? AND ({' OR '.join(conds)})", [u["school_id"], u["id"], *cids]


@auth.require("teacher", "admin")
async def exams_list(request: Request):
    where, args = _exam_scope(me(request))
    rows = db.q(f"""SELECT e.id, e.title, e.subject, e.kind, e.rule, e.status, e.status_msg, e.created_at, e.class_ids, e.owner_id,
                    u.name AS owner_name,
                    (SELECT COUNT(*) FROM questions q WHERE q.exam_id=e.id) AS nq,
                    (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id) AS nsub,
                    (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id AND s.status='done') AS ndone,
                    (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id AND s.needs_review=1 AND s.status='done') AS nreview,
                    (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id AND s.published=1) AS npub
                    FROM exams e LEFT JOIN users u ON u.id=e.owner_id WHERE {where} ORDER BY e.id DESC""", *args)
    names = {c["id"]: c["name"] for c in db.q("SELECT id, name FROM classes WHERE school_id=?", me(request)["school_id"])}
    for r in rows:
        r["class_names"] = [names.get(c, "已删除的班级") for c in r["class_ids"] or []]
    return ok(rows)


@auth.require("teacher")
async def exams_create(request: Request):
    u = me(request)
    b = await body(request)
    kind = b.get("kind")
    if kind not in ("A", "B"):
        raise ValueError("请选择试卷类型")
    mine = set(auth.teacher_class_ids(u["id"]))
    cids = [int(c) for c in b.get("class_ids") or [] if int(c) in mine]
    if not cids:
        raise ValueError("请至少选择一个任教班级（没有班级时，先在“我的班级”里用班级邀请码加入）")
    eid = db.insert("exams", school_id=u["school_id"], owner_id=u["id"], class_ids=cids,
                    title=str(b.get("title") or "").strip() or "未命名考试", subject=str(b.get("subject") or "数学"), kind=kind,
                    rule=b.get("rule") if b.get("rule") in ("answer_first", "steps") else "answer_first", created_at=db.now())
    if kind == "A":
        await run_in_threadpool(pipeline.setup_sheet, eid, b.get("layout") or {})
    return ok({"id": eid})


@auth.require("teacher", "admin")
async def exam_get(request: Request):
    u = me(request)
    e = auth.check_exam(u, pint(request))
    out = pipeline.load_exam(e["id"])
    out["can_edit"] = u["role"] == "teacher" and e["owner_id"] == u["id"]
    return ok(out)


@auth.require("teacher")
async def exam_patch(request: Request):
    u = me(request)
    e = auth.check_exam(u, pint(request), write=True)
    b = await body(request)
    fields = {k: b[k] for k in ("title", "subject") if k in b}
    if b.get("rule") in ("answer_first", "steps"):
        fields["rule"] = b["rule"]
    if isinstance(b.get("class_ids"), list):
        mine = set(auth.teacher_class_ids(u["id"]))
        cids = [int(c) for c in b["class_ids"] if int(c) in mine]
        if cids:
            fields["class_ids"] = cids
    db.update("exams", "id=?", (e["id"],), **fields)
    if "layout" in b:
        await run_in_threadpool(pipeline.setup_sheet, e["id"], b["layout"])
    return ok()


@auth.require("teacher")
async def exam_delete(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    with db.tx():
        for t, col in (("items", "submission_id IN (SELECT id FROM submissions WHERE exam_id=?)"), ("submissions", "exam_id=?"),
                       ("questions", "exam_id=?"), ("regions", "exam_id=?"), ("template_pages", "exam_id=?"), ("exams", "id=?")):
            db.run(f"DELETE FROM {t} WHERE {col}", e["id"])
    sysconf.audit(request, "exam_delete", e["title"], school_id=e["school_id"])
    return ok()


@auth.require("teacher")
async def questions_put(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    b = await body(request)
    if not isinstance(b.get("questions"), list):
        raise ValueError("格式错误")
    pipeline.save_questions(e["id"], b["questions"], keep_existing=False)
    return ok()


@auth.require("teacher")
async def regions_put(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    b = await body(request)
    pipeline.save_regions(e["id"], [r for r in b.get("regions", []) if r.get("bbox") and r.get("kind")])
    return ok()


@auth.require("teacher")
async def exam_original(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    rels = []
    for name, data in await save_uploads(request):
        rels += await run_in_threadpool(store_pages, data, name)
    db.update("exams", "id=?", (e["id"],), status="building", status_msg="已上传，排队处理中…")
    worker.enqueue(pipeline.build_from_original, e["id"], rels)
    return ok({"pages": len(rels)})


def exam_students(e: dict) -> list[dict]:
    cids = e["class_ids"] or []
    if not cids:
        return []
    return db.q(f"""SELECT s.id, s.student_no, s.name, c.name AS class_name FROM students s LEFT JOIN classes c ON c.id=s.class_id
                    WHERE s.class_id IN ({','.join('?' * len(cids))}) ORDER BY c.name, s.student_no""", *cids)


@auth.require("teacher")
async def sheet_pdf(request: Request):
    e = auth.check_exam(me(request), pint(request))
    if e["kind"] != "A":
        raise ValueError("只有答题卡类考试可以下载答题卡")
    lay = SH.Layout.from_dict(e["layout"] or {})

    def build():
        pages = []
        if request.query_params.get("students"):
            for st in exam_students(e):
                pages += SH.render_pages(lay, e["id"], student=st)
        return SH.pages_to_pdf(pages or SH.render_pages(lay, e["id"]))

    pdf = await run_in_threadpool(build)
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="answer_sheet_{e["id"]}.pdf"'})


@auth.require("teacher", "admin")
async def exam_roster(request: Request):
    return ok(exam_students(auth.check_exam(me(request), pint(request))))


# ---------------------------------------------------------------- 答卷
@auth.require("teacher")
async def submissions_upload(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    exam = pipeline.load_exam(e["id"])
    if not exam["pages"]:
        raise ValueError("请先准备模板（答题卡类自动生成；试卷作答类需要先上传原卷）")
    npages = len(exam["pages"])
    created = []
    for name, data in await save_uploads(request):
        rels = await run_in_threadpool(store_pages, data, name)
        groups = [rels[i:i + npages] for i in range(0, len(rels), npages)] if len(rels) > npages and len(rels) % npages == 0 else [rels]
        for gi, g in enumerate(groups):
            sid = db.insert("submissions", exam_id=e["id"], source_name=name if len(groups) == 1 else f"{name}#{gi + 1}", raw=g, created_at=db.now())
            worker.enqueue(pipeline.process_submission, sid)
            created.append(sid)
    return ok({"created": created})


@auth.require("teacher", "admin")
async def submissions_list(request: Request):
    e = auth.check_exam(me(request), pint(request))
    return ok(db.q("""SELECT s.id, s.source_name, s.status, s.status_msg, s.total, s.max_total, s.needs_review, s.published,
                      s.identify, s.issues, s.student_id, st.name, st.student_no FROM submissions s
                      LEFT JOIN students st ON st.id=s.student_id WHERE s.exam_id=? ORDER BY s.id""", e["id"]))


def submission_payload(sid: int, for_family: bool = False) -> dict:
    sub = db.one("SELECT * FROM submissions WHERE id=?", sid)
    exam = db.one("SELECT id, title, subject, kind, rule, owner_id FROM exams WHERE id=?", sub["exam_id"])
    items = db.q("SELECT * FROM items WHERE submission_id=? ORDER BY id", sid)
    qs = db.q("SELECT * FROM questions WHERE exam_id=? ORDER BY sort", sub["exam_id"])
    st = db.one("""SELECT s.id, s.name, s.student_no, c.name AS class_name FROM students s LEFT JOIN classes c ON c.id=s.class_id
                   WHERE s.id=?""", sub["student_id"]) if sub["student_id"] else None
    if for_family:
        for k in ("raw", "issues", "source_name"):
            sub.pop(k, None)
        for it in items:
            it.pop("crop", None)
    return {"submission": sub, "exam": exam, "items": items, "questions": qs, "student": st}


@auth.require("teacher", "admin", "student", "parent")
async def submission_get(request: Request):
    u = me(request)
    sub = auth.check_submission_view(u, pint(request))
    p = submission_payload(sub["id"], for_family=u["role"] in ("student", "parent"))
    p["can_edit"] = u["role"] == "teacher" and p["exam"]["owner_id"] == u["id"]
    return ok(p)


@auth.require("teacher")
async def submission_patch(request: Request):
    u = me(request)
    sid = pint(request)
    sub = db.one("SELECT * FROM submissions WHERE id=?", sid)
    if not sub:
        raise LookupError("答卷不存在")
    e = auth.check_exam(u, sub["exam_id"], write=True)
    b = await body(request)
    if "student_id" in b:
        stid = b["student_id"] or None
        if stid and stid not in {s["id"] for s in exam_students(e)}:
            raise ValueError("这名学生不在本场考试的班级里")
        db.update("submissions", "id=?", (sid,), student_id=stid, identify="manual")
    for it in b.get("items") or []:
        row = db.one("SELECT * FROM items WHERE id=? AND submission_id=?", it.get("id"), sid)
        if not row:
            continue
        fields = {"reviewed": 1}
        if "score" in it:
            sc = max(0.0, min(float(row["max_score"] or 0), float(it["score"])))
            fields.update(score=sc, correct=int(sc >= float(row["max_score"] or 0) > 0),
                          marks=[dict(m, text=f"{sc:g}") if m["type"] == "score" else m for m in (row["marks"] or [])])
        if "feedback" in it:
            fields["feedback"] = str(it["feedback"])
        db.update("items", "id=?", (row["id"],), **fields)
    if b.get("review_all"):
        db.run("UPDATE items SET reviewed=1 WHERE submission_id=?", sid)
    pipeline.recompute_total(sid)
    if "published" in b:
        if b["published"] and not db.one("SELECT student_id FROM submissions WHERE id=?", sid)["student_id"]:
            raise ValueError("请先为这份答卷选择学生，再发布")
        db.update("submissions", "id=?", (sid,), published=int(bool(b["published"])))
    return ok()


@auth.require("teacher")
async def submission_regrade(request: Request):
    sub = db.one("SELECT * FROM submissions WHERE id=?", pint(request))
    if not sub:
        raise LookupError("答卷不存在")
    auth.check_exam(me(request), sub["exam_id"], write=True)
    db.update("submissions", "id=?", (sub["id"],), status="queued", status_msg="重新批改排队中")
    worker.enqueue(pipeline.process_submission, sub["id"])
    return ok()


@auth.require("teacher")
async def submission_delete(request: Request):
    sub = db.one("SELECT * FROM submissions WHERE id=?", pint(request))
    if not sub:
        raise LookupError("答卷不存在")
    auth.check_exam(me(request), sub["exam_id"], write=True)
    db.run("DELETE FROM items WHERE submission_id=?", sub["id"])
    db.run("DELETE FROM submissions WHERE id=?", sub["id"])
    return ok()


@auth.require("teacher")
async def exam_publish(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    b = await body(request)
    cond = "" if b.get("include_review") else " AND needs_review=0"
    db.run(f"UPDATE submissions SET published=1 WHERE exam_id=? AND status='done' AND student_id IS NOT NULL{cond}", e["id"])
    return ok({"published": db.one("SELECT COUNT(*) AS c FROM submissions WHERE exam_id=? AND published=1", e["id"])["c"]})


@auth.require("teacher", "admin", "student", "parent")
async def submission_pdf(request: Request):
    from .. import render

    sub = auth.check_submission_view(me(request), pint(request))
    if sub["status"] != "done":
        raise LookupError("答卷尚未批改完成")
    pdf = await run_in_threadpool(render.submission_pdf, sub["id"])
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="marked_{sub["id"]}.pdf"'})


@auth.require("teacher", "admin")
async def exam_stats(request: Request):
    return ok(stats.exam_stats(auth.check_exam(me(request), pint(request))["id"]))


@auth.require("teacher", "admin")
async def exam_csv(request: Request):
    e = auth.check_exam(me(request), pint(request))
    qs = db.q("SELECT qno, score FROM questions WHERE exam_id=? ORDER BY sort", e["id"])
    subs = db.q("""SELECT s.id, s.total, s.max_total, st.name, st.student_no, c.name AS class_name FROM submissions s
                   LEFT JOIN students st ON st.id=s.student_id LEFT JOIN classes c ON c.id=st.class_id
                   WHERE s.exam_id=? AND s.status='done' ORDER BY st.student_no""", e["id"])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["学号", "姓名", "班级", "总分", "满分"] + [f"第{q['qno']}题({q['score']:g})" for q in qs])
    for s in subs:
        sc = {i["qno"]: i["score"] for i in db.q("SELECT qno, score FROM items WHERE submission_id=?", s["id"])}
        w.writerow([s["student_no"] or "", s["name"] or "未识别", s["class_name"] or "", s["total"], s["max_total"]] + [sc.get(q["qno"], "") for q in qs])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="scores_{e["id"]}.csv"'})


routes = [
    Route("/api/teacher/classes", my_classes), Route("/api/teacher/classes/join", join_class, methods=["POST"]),
    Route("/api/classes/{id:int}", class_detail),
    Route("/api/classes/{id:int}/students/import", class_import, methods=["POST"]),
    Route("/api/students/{id:int}/bind-code/reset", reset_bind_code, methods=["POST"]),
    Route("/api/students/{id:int}/profile", student_profile),
    Route("/api/exams", exams_list), Route("/api/exams", exams_create, methods=["POST"]),
    Route("/api/exams/{id:int}", exam_get), Route("/api/exams/{id:int}", exam_patch, methods=["PATCH"]),
    Route("/api/exams/{id:int}", exam_delete, methods=["DELETE"]),
    Route("/api/exams/{id:int}/questions", questions_put, methods=["PUT"]),
    Route("/api/exams/{id:int}/regions", regions_put, methods=["PUT"]),
    Route("/api/exams/{id:int}/original", exam_original, methods=["POST"]),
    Route("/api/exams/{id:int}/sheet.pdf", sheet_pdf),
    Route("/api/exams/{id:int}/roster", exam_roster),
    Route("/api/exams/{id:int}/submissions", submissions_list),
    Route("/api/exams/{id:int}/submissions", submissions_upload, methods=["POST"]),
    Route("/api/exams/{id:int}/publish", exam_publish, methods=["POST"]),
    Route("/api/exams/{id:int}/stats", exam_stats), Route("/api/exams/{id:int}/scores.csv", exam_csv),
    Route("/api/submissions/{id:int}", submission_get), Route("/api/submissions/{id:int}", submission_patch, methods=["PATCH"]),
    Route("/api/submissions/{id:int}", submission_delete, methods=["DELETE"]),
    Route("/api/submissions/{id:int}/regrade", submission_regrade, methods=["POST"]),
    Route("/api/submissions/{id:int}/marked.pdf", submission_pdf),
]
