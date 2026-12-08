"""多选题少选的得分规则（v1.1 T21）。

规则写法：
- ratio：按比例给分（默认，与升级前一致）：少选按“选对的个数 ÷ 正确选项数”给分，按 0.5 分取整；
- fixed:N：少选固定给 N 分（不超过本题满分）；
- zero：少选不给分。
有错选、不选时一律 0 分；全对满分。考试设置默认规则（exams.multi_partial_rule），单道题可以覆写（questions.multi_rule）。
"""
from __future__ import annotations

from . import db

RULE_LABELS = {"ratio": "按比例给分", "fixed": "少选固定给分", "zero": "少选不给分"}


def migrate(conn) -> None:
    ex = {r["name"] for r in conn.execute("PRAGMA table_info(exams)")}
    if "multi_partial_rule" not in ex:
        conn.execute("ALTER TABLE exams ADD COLUMN multi_partial_rule TEXT DEFAULT 'ratio'")
    if "score_step" not in ex:                                   # T18：打分板的给分步长（默认 1 分）
        conn.execute("ALTER TABLE exams ADD COLUMN score_step REAL DEFAULT 1")
    qs = {r["name"] for r in conn.execute("PRAGMA table_info(questions)")}
    if "multi_rule" not in qs:
        conn.execute("ALTER TABLE questions ADD COLUMN multi_rule TEXT DEFAULT ''")
    if "score_step" not in qs:
        conn.execute("ALTER TABLE questions ADD COLUMN score_step REAL DEFAULT 0")


def normalize(rule, allow_empty: bool = False) -> str:
    """校验并规范化规则字符串；接受 {"kind": "fixed", "score": 2} 形式。"""
    if isinstance(rule, dict):
        rule = f"fixed:{rule.get('score')}" if rule.get("kind") == "fixed" else rule.get("kind")
    rule = str(rule or "").strip()
    if not rule and allow_empty:
        return ""
    if rule in ("ratio", "zero"):
        return rule
    if rule.startswith("fixed:"):
        try:
            v = float(rule.split(":", 1)[1])
        except ValueError:
            v = -1
        if v < 0 or v > 100 or (v * 2) != int(v * 2):
            raise ValueError("少选固定分值必须是 0～100 之间、0.5 的整数倍")
        return f"fixed:{v:g}"
    raise ValueError("多选题少选规则只能是：按比例给分、少选固定给分、少选不给分")


def label(rule: str) -> str:
    rule = rule or "ratio"
    if rule.startswith("fixed:"):
        return f"少选给 {rule.split(':', 1)[1]} 分"
    return RULE_LABELS.get(rule, rule)


def effective(q: dict, exam: dict) -> str:
    return q.get("multi_rule") or exam.get("multi_partial_rule") or "ratio"


def partial_score(full: float, n_key: int, n_sel: int, rule: str) -> float:
    rule = rule or "ratio"
    if rule == "zero":
        return 0.0
    if rule.startswith("fixed:"):
        return min(full, float(rule.split(":", 1)[1]))
    return round(full / n_key * n_sel * 2) / 2


def affected(exam_id: int) -> dict:
    """规则修改后需要重算的多选题：返回未发布、已发布的变化数量（只统计分数会改变的）。"""
    plan = _plan(exam_id)
    return {"unpublished": sum(1 for p in plan if not p["published"]), "published": sum(1 for p in plan if p["published"])}


def _plan(exam_id: int) -> list[dict]:
    from .ai.grading import score_choice
    exam = db.one("SELECT * FROM exams WHERE id=?", exam_id)
    qs = {q["qno"]: q for q in db.q("SELECT * FROM questions WHERE exam_id=? AND qtype='multi'", exam_id)}
    if not qs:
        return []
    out = []
    for it in db.q(f"""SELECT i.*, s.published, s.student_id FROM items i JOIN submissions s ON s.id=i.submission_id
                       WHERE s.exam_id=? AND i.qno IN ({','.join('?' * len(qs))})""", exam_id, *qs):
        if it.get("score_source") == "teacher":      # 老师手动改过的分数不被规则重算覆盖
            continue
        q = {**qs[it["qno"]], "multi_rule_eff": effective(qs[it["qno"]], exam)}
        new, ok = score_choice(q, it.get("student_answer") or "")
        if it["score"] is None or abs(float(it["score"]) - new) > 1e-9:
            out.append({"item": it, "new": new, "correct": int(ok), "published": bool(it["published"])})
    return out


def rescore(exam_id: int, include_published: bool = False, on_change=None) -> dict:
    """按当前规则重算多选题。未发布的直接改；已发布的只有 include_published 时才改，并逐题回调 on_change（留痕、通知）。"""
    from . import pipeline
    done, skipped, subs = 0, 0, set()
    for p in _plan(exam_id):
        it = p["item"]
        if p["published"] and not include_published:
            skipped += 1
            continue
        mx = float(it["max_score"] or 0)
        db.update("items", "id=?", (it["id"],), score=p["new"], correct=p["correct"],
                  marks=pipeline.retick_marks(it.get("marks") or [], p["new"], mx, None, None))
        subs.add(it["submission_id"])
        done += 1
        if on_change:
            on_change(it, float(it["score"] or 0), p["new"])
    for s in subs:
        pipeline.recompute_total(s)
    return {"rescored": done, "published_pending": skipped}
