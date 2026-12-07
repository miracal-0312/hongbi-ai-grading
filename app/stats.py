"""成绩统计与学情分析。"""
from __future__ import annotations

import statistics
from collections import defaultdict

from . import campus, db


def _exam_subs(exam_id: int) -> list[dict]:
    """本场考试已批改的答卷；同一学生有多份时只取最新一份（重复上传不影响统计）。"""
    # 班级按答卷的班级快照（v1.1 T8）：学生转班后，旧考试仍算在当时的班级
    rows = db.q("""SELECT s.id, s.total, s.max_total, s.student_id, st.name, st.student_no,
                   COALESCE(s.class_id_snapshot, st.class_id) AS class_id, c.name AS class_name
                   FROM submissions s LEFT JOIN students st ON st.id = s.student_id
                   LEFT JOIN classes c ON c.id = COALESCE(s.class_id_snapshot, st.class_id)
                   WHERE s.exam_id=? AND s.status='done' ORDER BY s.id""", exam_id)
    latest = {}
    for r in rows:
        if r["student_id"]:
            latest[r["student_id"]] = r["id"]
    return [r for r in rows if not r["student_id"] or latest[r["student_id"]] == r["id"]]


def _summary(totals: list[float], mx: float) -> dict:
    return {"count": len(totals), "avg": round(statistics.mean(totals), 2), "max": max(totals), "min": min(totals),
            "pass_rate": round(sum(1 for t in totals if t >= 0.6 * mx) / len(totals), 3),
            "excellent_rate": round(sum(1 for t in totals if t >= 0.85 * mx) / len(totals), 3)}


def _is_correct(it: dict) -> bool:
    """完全正确：标记为正确且拿满该题分值（兼容历史部分得分被标成 correct=1 的数据）。"""
    mx = float(it.get("max_score") or 0)
    sc = float(it.get("score") or 0)
    return bool(it.get("correct")) and (sc >= mx - 1e-6 if mx > 0 else True)


def exam_stats(exam_id: int, class_id: int | None = None, allowed_class_ids: list[int] | None = None) -> dict:
    all_subs = _exam_subs(exam_id)
    if allowed_class_ids is not None:
        allow_set = set(allowed_class_ids)
        all_subs = [r for r in all_subs if r["class_id"] in allow_set]
        if class_id is not None and class_id not in allow_set:
            class_id = None
    qs = db.q("SELECT qno, qtype, score, knowledge FROM questions WHERE exam_id=? ORDER BY sort", exam_id)
    # 分班对比（始终基于全部答卷）
    classes = []
    if all_subs:
        mx0 = float(all_subs[0]["max_total"] or sum(float(q["score"] or 0) for q in qs) or 1)
        groups: dict = defaultdict(list)
        for r in all_subs:
            if r["class_id"]:
                groups[(r["class_id"], r["class_name"] or "?")].append(float(r["total"] or 0))
        classes = sorted(({"class_id": k[0], "name": k[1], **_summary(v, mx0)} for k, v in groups.items()), key=lambda x: x["name"])
    subs = [r for r in all_subs if r["class_id"] == class_id] if class_id else all_subs
    if not subs:
        return {"count": 0, "questions": [], "knowledge": [], "distribution": [], "ranking": [], "classes": classes, "class_id": class_id}
    totals = [float(s["total"] or 0) for s in subs]
    mx = float(subs[0]["max_total"] or sum(float(q["score"] or 0) for q in qs) or 1)
    ids = [s["id"] for s in subs]
    # 主观题还没有老师打分（score 为空或升级前待确认 ai_pending）的不计入题目统计（v1.1 T9）
    items = db.q(f"""SELECT submission_id, qno, score, max_score, correct, error_type FROM items
                     WHERE score IS NOT NULL
                       AND NOT (COALESCE(subjective,0)=1 AND COALESCE(score_source,'') NOT IN ('teacher','ai_legacy'))
                       AND submission_id IN ({','.join('?' * len(ids))})""", *ids)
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
            if not _is_correct(i) and i["error_type"] and i["error_type"] != "无错误":
                errs[i["error_type"]] += 1
        qrows.append({"qno": q["qno"], "qtype": q["qtype"], "score": q["score"], "knowledge": q["knowledge"],
                      "avg": round(got / len(its), 2) if its else 0, "rate": round(got / full, 3) if full else 0,
                      "correct_rate": round(sum(1 for i in its if _is_correct(i)) / len(its), 3) if its else 0,
                      "errors": sorted(errs.items(), key=lambda x: -x[1])[:3]})
        for k in [x.strip() for x in (q["knowledge"] or "未标注").replace("，", "、").split("、") if x.strip()]:
            kn[k][0] += got
            kn[k][1] += full
            kn[k][2].add(q["qno"])
    bins = [0] * 10
    for t in totals:
        bins[min(9, int(t / mx * 10))] += 1
    ranking = sorted(({"name": s["name"] or "未识别", "student_no": s["student_no"] or "", "class_name": s["class_name"] or "", "total": s["total"], "id": s["id"]} for s in subs),
                     key=lambda r: -(r["total"] or 0))
    return {
        "count": len(subs), "max_total": mx, "avg": round(statistics.mean(totals), 2), "max": max(totals), "min": min(totals),
        "std": round(statistics.pstdev(totals), 2), "pass_rate": round(sum(1 for t in totals if t >= 0.6 * mx) / len(totals), 3),
        "distribution": [{"range": f"{i * 10}%–{(i + 1) * 10}%", "count": c} for i, c in enumerate(bins)],
        "questions": qrows,
        "knowledge": sorted(({"name": k, "rate": round(v[0] / v[1], 3) if v[1] else 0, "questions": sorted(v[2], key=lambda x: int(x) if x.isdigit() else 0)}
                             for k, v in kn.items()), key=lambda r: r["rate"]),
        "ranking": ranking, "classes": classes, "class_id": class_id,
        "excellent_rate": round(sum(1 for t in totals if t >= 0.85 * mx) / len(totals), 3),
        "score_bands": campus.score_bands(totals, mx),
        "warnings": campus.exam_early_warnings(exam_id, subs, mx),
    }


def student_profile(student_id: int, published_only: bool = False, subjects: set[str] | None = None,
                    owner_id: int | None = None, term_id: int | None = None) -> dict:
    st = db.one("""SELECT s.id, s.name, s.student_no, s.class_id, s.school_id, COALESCE(s.enroll_status,'active') AS enroll_status,
                   c.name AS class_name, sc.name AS school_name FROM students s
                   LEFT JOIN classes c ON c.id=s.class_id LEFT JOIN schools sc ON sc.id=s.school_id WHERE s.id=?""", student_id)
    if not st:
        return {}
    conds = ["s.student_id=?", "s.status='done'"]
    args: list = [student_id]
    if published_only:
        conds.append("s.published=1")
    if term_id:
        conds.append("e.term_id=?")
        args.append(term_id)
    raw_subs = db.q(f"""SELECT s.id, s.exam_id, s.total, s.max_total, s.published, s.student_read_at,
                        s.parent_ack_at, s.parent_ack_by, s.parent_ack_note, s.created_at, s.class_id_snapshot,
                        e.title, e.subject, e.owner_id, e.term_id, e.group_id, e.score_mode, e.score_rule_id, e.score_rule_version FROM submissions s
                        JOIN exams e ON e.id = s.exam_id WHERE {' AND '.join(conds)} ORDER BY s.id""", *args)
    # 同一场考试若有重复答卷，只取最新一份
    latest_by_exam: dict[int, int] = {}
    for s in raw_subs:
        latest_by_exam[s["exam_id"]] = s["id"]
    subs = [s for s in raw_subs if latest_by_exam[s["exam_id"]] == s["id"]]
    subs.sort(key=lambda s: (s.get("created_at") or 0, s["id"]))
    if subjects is not None:
        subs = [s for s in subs if (s["subject"] or "").strip() in subjects or (owner_id is not None and s["owner_id"] == owner_id)]

    mastery = {
        r["item_id"]: bool(r["mastered"])
        for r in db.q("SELECT item_id, mastered FROM wrong_mastery WHERE student_id=?", student_id)
    }
    kn = defaultdict(lambda: [0.0, 0.0, 0])
    errs: dict[str, int] = defaultdict(int)
    wrong = []
    sub_weak_kps: dict[int, list[str]] = {}
    for s in subs:
        items = db.q("""SELECT i.id, i.qno, i.score, i.max_score, i.correct, i.error_type, q.knowledge, q.stem FROM items i
                        LEFT JOIN questions q ON q.exam_id=? AND q.qno=i.qno
                        WHERE i.submission_id=? AND i.score IS NOT NULL
                          AND NOT (COALESCE(i.subjective,0)=1 AND COALESCE(i.score_source,'') NOT IN ('teacher','ai_legacy'))
                        ORDER BY i.id""", s["exam_id"], s["id"])
        sub_kp_loss: dict[str, float] = defaultdict(float)
        for it in items:
            ok = _is_correct(it)
            sc = float(it["score"] or 0)
            mx = float(it["max_score"] or 0)
            for k in [x.strip() for x in (it["knowledge"] or "未标注").replace("，", "、").split("、") if x.strip()]:
                kn[k][0] += sc
                kn[k][1] += mx
                kn[k][2] += 0 if ok else 1
                if not ok and mx > sc:
                    sub_kp_loss[k] += (mx - sc)
            if not ok:
                if it["error_type"] and it["error_type"] != "无错误":
                    errs[it["error_type"]] += 1
                wrong.append({
                    "item_id": it["id"], "exam": s["title"], "exam_id": s["exam_id"], "subject": s["subject"] or "",
                    "submission_id": s["id"], "qno": it["qno"], "knowledge": it["knowledge"] or "",
                    "score": it["score"], "max_score": it["max_score"], "error_type": it["error_type"] or "",
                    "stem": (it["stem"] or "")[:120], "created_at": s["created_at"],
                    "mastered": mastery.get(it["id"], False),
                })
        sub_weak_kps[s["id"]] = [k for k, _ in sorted(sub_kp_loss.items(), key=lambda x: -x[1])[:3]]

    knowledge = sorted(({"name": k, "rate": round(v[0] / v[1], 3) if v[1] else 0, "wrong": v[2]} for k, v in kn.items()), key=lambda r: r["rate"])
    from . import assigned as _asg
    exams_out = []
    asg_cache: dict[int, dict] = {}
    for s in subs:
        if s.get("score_mode") == "assigned" and s["exam_id"] not in asg_cache:
            asg_cache[s["exam_id"]] = _asg.ensure({"id": s["exam_id"], "score_mode": s["score_mode"], "score_rule_id": s["score_rule_id"],
                                                    "score_rule_version": s["score_rule_version"]})
        a = asg_cache.get(s["exam_id"], {}).get(student_id) if s.get("published") else None
        cavg, crank = _class_avg_and_rank(s["exam_id"], s.get("class_id_snapshot") or st.get("class_id"), s["total"], published_only=published_only)
        exams_out.append({
            "submission_id": s["id"], "exam_id": s["exam_id"], "title": s["title"], "subject": s["subject"] or "",
            "term_id": s.get("term_id"), "group_id": s.get("group_id"),
            "total": s["total"], "max_total": s["max_total"], "published": s["published"], "created_at": s["created_at"],
            "class_avg": cavg, "rank": crank,
            "score_mode": s.get("score_mode") or "raw",       # v1.1 T7：赋分考试同时给出原始分和赋分
            "assigned": a["assigned"] if a else None, "assigned_level": a["level"] if a else "",
            "student_read_at": s.get("student_read_at") or 0,
            "unread": bool(s.get("published")) and not (s.get("student_read_at") or 0),
            "parent_ack_at": s.get("parent_ack_at") or 0,
            "parent_ack_by": s.get("parent_ack_by") or "",
            "parent_ack_note": s.get("parent_ack_note") or "",
        })

    # 最近一次考试摘要（含与班均差值、较上次同科/总体进退步、主要丢分知识点，P-3）
    latest_summary = None
    if exams_out:
        lat = exams_out[-1]
        prev = next((e for e in reversed(exams_out[:-1]) if e["subject"] and e["subject"] == lat["subject"]), None)
        if not prev and len(exams_out) >= 2:
            prev = exams_out[-2]
        vs_avg = round(float(lat["total"] or 0) - float(lat["class_avg"]), 1) if lat["class_avg"] is not None else None
        prev_delta = None
        if prev:
            r_cur = (float(lat["total"] or 0) / float(lat["max_total"])) if lat["max_total"] else 0.0
            r_prv = (float(prev["total"] or 0) / float(prev["max_total"])) if prev["max_total"] else 0.0
            prev_delta = {
                "prev_title": prev["title"],
                "same_subject": bool(prev["subject"] and prev["subject"] == lat["subject"]),
                "score_delta": round(float(lat["total"] or 0) - float(prev["total"] or 0), 1),
                "rate_delta": round((r_cur - r_prv) * 100, 1),
            }
        latest_summary = {
            **lat,
            "vs_avg": vs_avg,
            "prev_delta": prev_delta,
            "weak_kps": sub_weak_kps.get(lat["submission_id"], []),
        }

    return {
        "student": st,
        "exams": exams_out,
        "subjects": sorted({e["subject"] for e in exams_out if e["subject"]}),
        "latest_summary": latest_summary,
        "unread_count": sum(1 for e in exams_out if e["unread"]),
        "knowledge": knowledge,
        "weak": [k for k in knowledge if k["rate"] < 0.6][:5],
        "error_types": sorted(errs.items(), key=lambda x: -x[1]),
        "wrong": wrong,
        "scope_subjects": sorted(subjects) if subjects is not None else None,
    }


def _class_avg_and_rank(exam_id: int, class_id: int | None, total, published_only: bool = False) -> tuple[float | None, dict]:
    """按学生所在班级计算均分与排名（每人只取最新一份；学生/家长端仅统计已发布答卷，S-2）。"""
    conds = ["s.exam_id=?", "s.status='done'", "s.student_id IS NOT NULL"]
    args: list = [exam_id]
    if published_only:
        conds.append("s.published=1")
    if class_id is not None:
        conds.append("COALESCE(s.class_id_snapshot, st.class_id)=?")
        args.append(class_id)
    rows = db.q(f"""SELECT s.id, s.student_id, s.total FROM submissions s
                    JOIN students st ON st.id = s.student_id
                    WHERE {' AND '.join(conds)} ORDER BY s.id""", *args)
    latest: dict[int, float] = {}
    for r in rows:
        latest[r["student_id"]] = float(r["total"] or 0)
    totals = list(latest.values())
    if not totals:
        return None, {"rank": None, "of": 0}
    avg = round(statistics.mean(totals), 1)
    my = float(total or 0)
    better = sum(1 for t in totals if t > my)
    return avg, {"rank": better + 1, "of": len(totals)}
