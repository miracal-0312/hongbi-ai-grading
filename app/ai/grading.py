"""评分规则（服务器端强制执行，不依赖模型自己打的分）。"""
from __future__ import annotations

import math

from .offline import answers_equal


def _num(v) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0.0
    return x if math.isfinite(x) else 0.0


def clamp(v, mx: float) -> float:
    return round(max(0.0, min(mx, _num(v))) * 2) / 2


def letters(s: str) -> str:
    return "".join(sorted(set(c for c in (s or "").upper() if c in "ABCDEFG")))


def score_choice(q: dict, selected: str) -> tuple[float, bool]:
    """单选：对得满分；多选：全对满分，有错选、不选 0 分，少选按规则给分（v1.1 T21，见 app/multirule.py）。"""
    key, sel, full = letters(q.get("answer", "")), letters(selected), float(q.get("score") or 0)
    if not key or not sel:
        return 0.0, False
    if sel == key:
        return full, True
    if q["qtype"] == "multi" and set(sel) <= set(key):
        from ..multirule import partial_score
        return partial_score(full, len(key), len(sel), q.get("multi_rule_eff") or "ratio"), False
    return 0.0, False


def score_item(q: dict, res: dict, rule: str) -> dict:
    """根据模型/离线结果计算得分。返回 {score, correct, step_scores}。"""
    full = float(q.get("score") or 0)
    qtype = q["qtype"]
    if qtype in ("choice", "multi"):
        s, ok = score_choice(q, res.get("student_final_answer", ""))
        return {"score": s, "correct": ok, "step_scores": []}
    fc = res.get("final_correct")
    det_eq = answers_equal(res.get("student_final_answer", ""), q.get("answer", ""))
    if fc is None:
        fc = det_eq
    fc = bool(fc) if not isinstance(fc, str) else fc.strip().lower() in {"true", "1", "yes"}
    if qtype == "fill":
        # 填空题防提示词注入与误判复核：当模型结论与确定性答案比对不一致时，标记进入人工复核
        stu_ans = str(res.get("student_final_answer") or "").strip()
        std_ans = str(q.get("answer") or "").strip()
        if stu_ans and std_ans and fc != det_eq:
            res["_fill_mismatch"] = True
        return {"score": full if fc else 0.0, "correct": fc, "step_scores": []}
    rubric = q.get("rubric") or []
    raw_steps = res.get("steps") if isinstance(res.get("steps"), list) else []
    if not rubric:
        return {"score": full if fc else 0.0, "correct": fc, "step_scores": []}
    steps = []
    for i, r in enumerate(rubric):
        item = raw_steps[i] if i < len(raw_steps) and isinstance(raw_steps[i], dict) else {}
        steps.append(clamp(item.get("score"), float(r.get("score") or 0)))
    if rule == "answer_first" and not fc:
        steps = [0.0] * len(steps)
    total = min(full, sum(steps)) if full else sum(steps)
    ok = bool(fc) and (total >= full - 1e-6 if full > 0 else True)
    return {"score": total, "correct": ok, "step_scores": steps}
