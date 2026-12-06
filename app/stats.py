"""成绩统计与学情分析。"""
from __future__ import annotations

import statistics
from collections import defaultdict

from . import db


def exam_stats(exam_id: int) -> dict:
    subs = db.q("""SELECT s.id, s.total, s.max_total, st.name, st.student_no FROM submissions s
                   LEFT JOIN students st ON st.id = s.student_id WHERE s.exam_id=? AND s.status='done'""", exam_id)
    qs = db.q("SELECT qno, qtype, score, knowledge FROM questions WHERE exam_id=? ORDER BY sort", exam_id)
    if not subs:
        return {"count": 0, "questions": [], "knowledge": [], "distribution": [], "ranking": []}
    totals = [float(s["total"] or 0) for s in subs]
    mx = float(subs[0]["max_total"] or sum(float(q["score"] or 0) for q in qs) or 1)
    ids = [s["id"] for s in subs]
    items = db.q(f"SELECT submission_id, qno, score, max_score, correct, error_type FROM items WHERE submission_id IN ({','.join('?' * len(ids))})", *ids)
    by_q: dict[str, list] = defaultdict(list)
    for it in items:
        by_q[it["qno"]].append(it)
    qrows, kn = [], defaultdict(lambda: [0.0, 0.0, set()])
    for q in qs:
        its = by_q.get(q["qno"], [])
        got = sum(float(i["score"] or 0) for i in its)
        full = float(q["score"] or 0) * len(its)
        errs: dict[str, int] = defaultdict(int)
        for i in its:
            if not i["correct"] and i["error_type"] and i["error_type"] != "无错误":
                errs[i["error_type"]] += 1
        qrows.append({"qno": q["qno"], "qtype": q["qtype"], "score": q["score"], "knowledge": q["knowledge"],
                      "avg": round(got / len(its), 2) if its else 0, "rate": round(got / full, 3) if full else 0,
                      "correct_rate": round(sum(1 for i in its if i["correct"]) / len(its), 3) if its else 0,
                      "errors": sorted(errs.items(), key=lambda x: -x[1])[:3]})
        for k in [x.strip() for x in (q["knowledge"] or "未标注").replace("，", "、").split("、") if x.strip()]:
            kn[k][0] += got
            kn[k][1] += full
            kn[k][2].add(q["qno"])
    bins = [0] * 10
    for t in totals:
        bins[min(9, int(t / mx * 10))] += 1
    ranking = sorted(({"name": s["name"] or "未识别", "student_no": s["student_no"] or "", "total": s["total"], "id": s["id"]} for s in subs),
                     key=lambda r: -(r["total"] or 0))
    return {
        "count": len(subs), "max_total": mx, "avg": round(statistics.mean(totals), 2), "max": max(totals), "min": min(totals),
        "std": round(statistics.pstdev(totals), 2), "pass_rate": round(sum(1 for t in totals if t >= 0.6 * mx) / len(totals), 3),
        "distribution": [{"range": f"{i * 10}%–{(i + 1) * 10}%", "count": c} for i, c in enumerate(bins)],
        "questions": qrows,
        "knowledge": sorted(({"name": k, "rate": round(v[0] / v[1], 3) if v[1] else 0, "questions": sorted(v[2], key=lambda x: int(x) if x.isdigit() else 0)}
                             for k, v in kn.items()), key=lambda r: r["rate"]),
        "ranking": ranking,
    }


def student_profile(student_id: int, published_only: bool = False) -> dict:
    st = db.one("""SELECT s.id, s.name, s.student_no, s.class_id, c.name AS class_name, sc.name AS school_name FROM students s
                   LEFT JOIN classes c ON c.id=s.class_id LEFT JOIN schools sc ON sc.id=s.school_id WHERE s.id=?""", student_id)
    if not st:
        return {}
    cond = " AND s.published=1" if published_only else ""
    subs = db.q(f"""SELECT s.id, s.exam_id, s.total, s.max_total, s.published, s.created_at, e.title, e.subject FROM submissions s
                    JOIN exams e ON e.id = s.exam_id WHERE s.student_id=? AND s.status='done'{cond} ORDER BY s.created_at""", student_id)
    kn = defaultdict(lambda: [0.0, 0.0, 0])
    errs: dict[str, int] = defaultdict(int)
    wrong = []
    for s in subs:
        items = db.q("""SELECT i.qno, i.score, i.max_score, i.correct, i.error_type, q.knowledge, q.stem FROM items i
                        LEFT JOIN questions q ON q.exam_id=? AND q.qno=i.qno WHERE i.submission_id=?""", s["exam_id"], s["id"])
        for it in items:
            for k in [x.strip() for x in (it["knowledge"] or "未标注").replace("，", "、").split("、") if x.strip()]:
                kn[k][0] += float(it["score"] or 0)
                kn[k][1] += float(it["max_score"] or 0)
                kn[k][2] += 0 if it["correct"] else 1
            if not it["correct"]:
                if it["error_type"] and it["error_type"] != "无错误":
                    errs[it["error_type"]] += 1
                wrong.append({"exam": s["title"], "submission_id": s["id"], "qno": it["qno"], "knowledge": it["knowledge"],
                              "score": it["score"], "max_score": it["max_score"], "error_type": it["error_type"], "stem": (it["stem"] or "")[:80]})
    knowledge = sorted(({"name": k, "rate": round(v[0] / v[1], 3) if v[1] else 0, "wrong": v[2]} for k, v in kn.items()), key=lambda r: r["rate"])
    return {
        "student": st,
        "exams": [{"submission_id": s["id"], "exam_id": s["exam_id"], "title": s["title"], "subject": s["subject"], "total": s["total"],
                   "max_total": s["max_total"], "published": s["published"], "created_at": s["created_at"],
                   "class_avg": _avg(s["exam_id"]), "rank": _rank(s["exam_id"], s["total"])} for s in subs],
        "knowledge": knowledge,
        "weak": [k for k in knowledge if k["rate"] < 0.6][:5],
        "error_types": sorted(errs.items(), key=lambda x: -x[1]),
        "wrong": wrong[-50:],
    }


def _avg(exam_id: int) -> float | None:
    r = db.one("SELECT AVG(total) AS a FROM submissions WHERE exam_id=? AND status='done' AND student_id IS NOT NULL", exam_id)
    return round(r["a"], 1) if r and r["a"] is not None else None


def _rank(exam_id: int, total) -> dict:
    rows = db.q("SELECT total FROM submissions WHERE exam_id=? AND status='done' AND student_id IS NOT NULL", exam_id)
    better = sum(1 for r in rows if (r["total"] or 0) > (total or 0))
    return {"rank": better + 1, "of": len(rows)}
