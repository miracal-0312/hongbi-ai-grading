"""阅卷方式：AI 参考分 + 老师打分（v1.1 T9）。

硬性规则（2026-12-06 确认）：任何场景都不允许 AI 直接给主观题打分。
- 客观题（单选、多选、填空的标准答案题）：系统 / AI 直接判分（score_source = omr / ai）。
- 主观题（解答题）：正式分数 score 只能由老师打分的接口写入（score_source = teacher）。
  双评（grading_mode = ai_assist）时，AI 的结果只写入 ai_ref_score / ai_ref_steps / ai_ref_comment；
  不开双评（teacher_only，默认）时不调用 AI。
- 发布前检查：主观题都必须是老师给的分（升级前已经发布的 AI 分数记为 ai_legacy，保留原样）。
"""
from __future__ import annotations

from . import db

OBJECTIVE = ("choice", "multi", "fill")
GRADING_MODES = {"teacher_only": "老师打分（主观题不调用 AI）", "ai_assist": "双评：AI 参考 + 老师打分"}
OFFICIAL = ("teacher", "ai_legacy")           # 主观题“有正式分”的来源
SOURCE_LABELS = {"omr": "涂卡识别", "ai": "AI 判分（客观题）", "teacher": "老师打分", "ai_legacy": "升级前 AI 给分（已发布）",
                 "ai_pending": "升级前 AI 给分（待老师确认）", "cleared": "待老师打分", "": ""}


def is_subjective(qtype: str | None) -> bool:
    return (qtype or "solve") not in OBJECTIVE


# 主观题还没有正式分：分数为空，或来源不是老师（升级前未复核、未发布的 AI 分数）
PENDING_COND = "i.subjective=1 AND (i.score IS NULL OR COALESCE(i.score_source,'') NOT IN ('teacher','ai_legacy'))"


def teacher_fields(uid: int | None) -> dict:
    return {"score_source": "teacher", "graded_by": uid, "graded_at": db.now()}


def pending_count(submission_id: int) -> int:
    return db.one(f"SELECT COUNT(*) AS n FROM items i WHERE i.submission_id=? AND {PENDING_COND}", submission_id)["n"]


def pending_by_submission(exam_id: int) -> dict[int, int]:
    return {r["submission_id"]: r["n"] for r in db.q(
        f"""SELECT i.submission_id, COUNT(*) AS n FROM items i JOIN submissions s ON s.id=i.submission_id
            WHERE s.exam_id=? AND {PENDING_COND} GROUP BY i.submission_id""", exam_id)}


def check_publishable(submission_id: int) -> None:
    n = pending_count(submission_id)
    if n:
        raise ValueError(f"还有 {n} 道主观题没有老师打分，不能发布")
    from . import gradework                         # v1.1 T20：未处理的问题卷
    p = gradework.open_count(submission_id)
    if p:
        raise ValueError(f"还有 {p} 个问题卷没有处理，不能发布")


def official_score(it: dict) -> float | None:
    """统计用的正式分：主观题没有老师分数时返回 None。"""
    if it.get("subjective") and (it.get("score") is None or (it.get("score_source") or "") not in OFFICIAL):
        return None
    return float(it.get("score") or 0)


# ---------------------------------------------------------------- 迁移
def migrate(conn) -> None:
    have = {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
    for c, ddl in (("ai_ref_score", "REAL"), ("ai_ref_comment", "TEXT DEFAULT ''"), ("ai_ref_steps", "TEXT DEFAULT '[]'"),
                   ("score_source", "TEXT DEFAULT ''"), ("graded_by", "INTEGER"), ("graded_at", "REAL"),
                   ("subjective", "INTEGER DEFAULT 0"), ("pending_marks", "TEXT DEFAULT '[]'")):
        if c not in have:
            conn.execute(f"ALTER TABLE items ADD COLUMN {c} {ddl}")
    ex = {r["name"] for r in conn.execute("PRAGMA table_info(exams)")}
    if "grading_mode" not in ex:
        conn.execute("ALTER TABLE exams ADD COLUMN grading_mode TEXT DEFAULT 'teacher_only'")
        conn.execute("UPDATE exams SET grading_mode='ai_assist'")       # 升级前的考试都用过 AI：保留 AI 参考
    # 存量题目：标记主观题，按规划第 12 节第 4 条处理来源（仅处理旧库中已有分数的记录，不误改 v1.1 待打分空分题）
    conn.execute("""UPDATE items SET subjective=1 WHERE COALESCE(score_source,'')='' AND EXISTS (
                      SELECT 1 FROM submissions s JOIN questions q ON q.exam_id=s.exam_id
                      WHERE s.id=items.submission_id AND q.qno=items.qno AND q.qtype NOT IN ('choice','multi','fill'))""")
    conn.execute("""UPDATE items SET ai_ref_score=score, ai_ref_steps=step_scores, ai_ref_comment=feedback
                    WHERE subjective=1 AND score IS NOT NULL AND COALESCE(score_source,'')='' AND ai_ref_score IS NULL""")
    conn.execute("UPDATE items SET score_source='teacher' WHERE subjective=1 AND score IS NOT NULL AND COALESCE(score_source,'')='' AND reviewed=1")
    conn.execute("""UPDATE items SET score_source='ai_legacy' WHERE subjective=1 AND score IS NOT NULL AND COALESCE(score_source,'')='' AND
                    (SELECT published FROM submissions s WHERE s.id=items.submission_id)=1""")
    conn.execute("UPDATE items SET score_source='ai_pending' WHERE subjective=1 AND score IS NOT NULL AND COALESCE(score_source,'')=''")
    conn.execute("UPDATE items SET score_source='ai' WHERE subjective=0 AND COALESCE(score_source,'')=''")
    # 有待老师确认的主观题的答卷：总分只计正式分，并标记需要复核（迁移演练发现，2026-12-07）
    conn.execute("UPDATE submissions SET needs_review=1, total=(SELECT COALESCE(SUM(i.score),0) FROM items i "
                 "WHERE i.submission_id=submissions.id AND i.score IS NOT NULL "
                 "AND NOT (i.subjective=1 AND COALESCE(i.score_source,'') NOT IN ('teacher','ai_legacy'))) "
                 "WHERE id IN (SELECT submission_id FROM items WHERE subjective=1 AND score_source IN ('ai_pending','cleared')) "
                 "AND COALESCE(published,0)=0")


def legacy_report(school_id: int) -> dict:
    """升级时的处理统计（校长在学校概览里看到，可以一键清空待确认的 AI 分数）。"""
    rows = db.q("""SELECT i.score_source, COUNT(*) AS n FROM items i JOIN submissions s ON s.id=i.submission_id
                   JOIN exams e ON e.id=s.exam_id WHERE e.school_id=? AND i.subjective=1
                   AND i.score_source IN ('ai_legacy','ai_pending') AND i.graded_by IS NULL GROUP BY i.score_source""", school_id)
    d = {r["score_source"]: r["n"] for r in rows}
    return {"ai_legacy": d.get("ai_legacy", 0), "ai_pending": d.get("ai_pending", 0)}


def clear_legacy_pending(school_id: int) -> int:
    """把升级前 AI 给分、未复核、未发布的主观题分数清空（AI 分数已保存在参考分里），等老师打分。"""
    ids = [r["id"] for r in db.q("""SELECT i.id FROM items i JOIN submissions s ON s.id=i.submission_id JOIN exams e ON e.id=s.exam_id
                                    WHERE e.school_id=? AND i.subjective=1 AND i.score_source='ai_pending'""", school_id)]
    with db.tx():
        for i in ids:
            db.run("UPDATE items SET score=NULL, score_source='cleared', pending_marks=marks, marks='[]', correct=0 WHERE id=?", i)
        subs = {r["submission_id"] for r in db.q(f"SELECT DISTINCT submission_id FROM items WHERE id IN ({','.join('?' * len(ids)) or 'NULL'})", *ids)}
    from . import pipeline
    for s in subs:
        pipeline.recompute_total(s)
    return len(ids)


# ---------------------------------------------------------------- AI 偏差报告
def _dev_rows(where: str, *args) -> list[dict]:
    return db.q(f"""SELECT i.qno, i.score, i.ai_ref_score, i.max_score, q.qtype, e.id AS exam_id, e.title, COALESCE(sj.name, e.subject, '') AS subject
                    FROM items i JOIN submissions s ON s.id=i.submission_id JOIN exams e ON e.id=s.exam_id
                    LEFT JOIN questions q ON q.exam_id=e.id AND q.qno=i.qno LEFT JOIN subjects sj ON sj.id=e.subject_id
                    WHERE i.subjective=1 AND i.score_source='teacher' AND i.score IS NOT NULL AND i.ai_ref_score IS NOT NULL AND {where}""", *args)


def _agg(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    diffs = [float(r["ai_ref_score"]) - float(r["score"]) for r in rows]
    full = sum(float(r["max_score"] or 0) for r in rows) or 1
    return {"n": n, "agree_rate": round(sum(1 for d in diffs if abs(d) < 1e-6) / n, 3),
            "within_1": round(sum(1 for d in diffs if abs(d) <= 1 + 1e-6) / n, 3),
            "mean_abs": round(sum(abs(d) for d in diffs) / n, 2), "bias": round(sum(diffs) / n, 2),
            "rel_abs": round(sum(abs(d) for d in diffs) / full, 3)}


def deviation(exam_id: int | None = None, school_id: int | None = None) -> dict:
    """AI 参考分与老师正式分的偏差：一致率、±1 分以内比例、平均绝对偏差、偏高 / 偏低（AI − 老师）。

    只统计老师已打分、且有 AI 参考分的主观题。用于判断双评时 AI 参考是否可信，不影响任何分数。
    """
    if exam_id:
        rows = _dev_rows("e.id=?", exam_id)
        by: dict = {}
        for r in rows:
            by.setdefault(r["qno"], []).append(r)
        qs = sorted(by, key=lambda x: (int(x) if str(x).isdigit() else 999, str(x)))
        return {"overall": _agg(rows), "by_question": [{"qno": q, "qtype": by[q][0]["qtype"], **_agg(by[q])} for q in qs]}
    rows = _dev_rows("e.school_id=?", school_id)
    groups: dict = {}
    for r in rows:
        groups.setdefault((r["subject"] or "未设学科", r["qtype"] or "solve"), []).append(r)
    return {"overall": _agg(rows), "by_subject_type": [{"subject": k[0], "qtype": k[1], **_agg(v)} for k, v in sorted(groups.items())]}
