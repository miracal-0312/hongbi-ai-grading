"""离线模式：不调用大模型，用 OCR + 规则比对批改（适合印刷体或工整书写的演示；手写识别能力有限）。
也提供答案比较等通用工具函数。"""
from __future__ import annotations

import re

import cv2
import numpy as np

_TRANS = str.maketrans({
    "（": "(", "）": ")", "，": ",", "：": ":", "；": ";", "＝": "=", "－": "-", "−": "-", "—": "-", "–": "-",
    "×": "*", "x": "x", "÷": "/", "／": "/", "＋": "+", "。": "", "．": ".", "　": "", "’": "'", "＜": "<", "＞": ">",
})


def norm_answer(s: str) -> str:
    s = (s or "").translate(_TRANS).lower()
    s = re.sub(r"^\s*(答|解)\s*[:：]?", "", s)
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"(km/h|m/s|cm|mm|kg|km|m|s|n|j|w|元|个|度)$", "", s)
    return s.strip(".,;")


def _value(s: str) -> str:
    n = norm_answer(s)
    return n.split("=")[-1] if "=" in n else n


def _num(s: str) -> float | None:
    try:
        if re.fullmatch(r"-?\d+(\.\d+)?/\d+(\.\d+)?", s):
            a, b = s.split("/")
            return float(a) / float(b)
        return float(s)
    except (ValueError, ZeroDivisionError):
        return None


def answers_equal(student: str, key: str) -> bool:
    a, b = norm_answer(student), norm_answer(key)
    if not a or not b:
        return False
    if a == b:
        return True
    va, vb = _value(student), _value(key)
    if va and va == vb:
        return True
    na, nb = _num(va), _num(vb)
    return na is not None and nb is not None and abs(na - nb) <= 1e-6 * max(1, abs(nb))


def final_from_lines(lines: list[str]) -> str:
    for ln in reversed(lines):
        t = ln.strip()
        if not t:
            continue
        m = re.match(r"^\s*答\s*[:：]?\s*(.*)$", t)
        return m.group(1) if m else t
    return ""


def ocr_lines(img: np.ndarray, whitelist: str | None = None, psm: int = 6) -> list[str]:
    import pytesseract

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    gray = cv2.copyMakeBorder(gray, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    cfg = f"--psm {psm}"
    if whitelist:
        cfg += f" -c tessedit_char_whitelist={whitelist}"
    text = pytesseract.image_to_string(gray, lang="eng" if whitelist else "chi_sim+eng", config=cfg)
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def grade_offline(q: dict, ink_img: np.ndarray) -> dict:
    """ink_img：只含学生笔迹的图像（白底黑字）。"""
    if q["qtype"] in ("choice", "multi"):
        lines = ocr_lines(ink_img, whitelist="ABCD", psm=7)
        sel = "".join(sorted(set("".join(lines)) & set("ABCD")))
        return {"recognized_lines": lines, "student_final_answer": sel, "final_correct": None,
                "steps": [], "confidence": "medium" if sel else "low",
                "feedback": "", "error_type": "", "error_line": 0, "error_location": ""}
    lines = ocr_lines(ink_img)
    final = final_from_lines(lines)
    ok = answers_equal(final, q.get("answer", ""))
    rubric = q.get("rubric") or []
    steps = [{"score": float(r.get("score") or 0) if ok else 0, "comment": "离线模式按最终答案判定", "line": 0} for r in rubric]
    return {
        "recognized_lines": lines, "student_final_answer": final, "final_correct": ok, "steps": steps,
        "error_type": "无错误" if ok else "计算错误", "error_line": 0 if ok else len(lines),
        "error_location": "" if ok else "最终答案与标准答案不一致",
        "feedback": "最终答案正确。" if ok else f"最终答案与标准答案不一致，请检查计算过程。",
        "confidence": "medium" if lines else "low",
    }
