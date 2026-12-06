"""B 类：学生直接在试卷上作答。核心思路：原卷即模板。

- segment：对原卷做 OCR，按题号切题（题干 + 作答区），并猜测题型和分值
- match_and_align：判断学生页对应原卷第几页，并用特征点匹配把学生页对齐到原卷
- ink_mask：对齐后用“学生页 − 原卷页”提取学生笔迹
"""
from __future__ import annotations

import re

import cv2
import numpy as np

from ..config import settings

QNO_RE = re.compile(r"^\s*[（(]?\s*(\d{1,2})\s*[)）]?\s*[\.．、,，:：]")
SCORE_RE = re.compile(r"[（(]\s*(\d{1,2})\s*分\s*[)）]")


# ---------------------------------------------------------------- OCR 与切题
def ocr_lines(img: np.ndarray, lang: str | None = None) -> list[dict]:
    """返回文本行：[{text, x, y, w, h}]（像素坐标）。"""
    import pytesseract

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    data = pytesseract.image_to_data(gray, lang=lang or settings.ocr_lang, config="--psm 3",
                                     output_type=pytesseract.Output.DICT)
    groups: dict[tuple, dict] = {}
    for i, word in enumerate(data["text"]):
        if not word.strip():
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        g = groups.setdefault(key, {"words": [], "x0": x, "y0": y, "x1": x + w, "y1": y + h})
        g["words"].append((x, word))
        g["x0"], g["y0"] = min(g["x0"], x), min(g["y0"], y)
        g["x1"], g["y1"] = max(g["x1"], x + w), max(g["y1"], y + h)
    lines = []
    for g in groups.values():
        text = "".join(w for _, w in sorted(g["words"]))
        lines.append({"text": text, "x": g["x0"], "y": g["y0"], "w": g["x1"] - g["x0"], "h": g["y1"] - g["y0"]})
    lines.sort(key=lambda l: (l["y"], l["x"]))
    return lines


def guess_type(text: str) -> str:
    t = text.replace(" ", "")
    if re.search(r"[（(]\s*[)）]", text) or re.search(r"A[\.．、].*B[\.．、].*C[\.．、]", t):
        return "multi" if "多项" in t or "多选" in t else "choice"
    if "_" in text or "＿" in text or "▁" in text:
        return "fill"
    return "solve"


def segment(pages: list[np.ndarray]) -> tuple[list[dict], list[dict]]:
    """对原卷切题。返回（区域列表，题目骨架）。区域 bbox 为页面比例坐标。"""
    regions: list[dict] = []
    questions: list[dict] = []
    last_q = 0
    for pi, img in enumerate(pages, start=1):
        H, W = img.shape[:2]
        lines = ocr_lines(img)
        if not lines:
            continue
        left_edge = min(l["x"] for l in lines)
        content_x0 = max(0, left_edge - 10)
        # 作答区一般占满版心：右边界取“最右的文字”和“与左边距对称的位置”中较大者
        content_x1 = min(W, max(max(l["x"] + l["w"] for l in lines) + 10, W - content_x0))
        starts = []
        for idx, l in enumerate(lines):
            m = QNO_RE.match(l["text"])
            if not m or l["x"] > left_edge + 0.08 * W:
                continue
            n = int(m.group(1))
            if n == last_q + 1 or (not starts and last_q == 0 and n >= 1):
                starts.append((n, idx))
                last_q = n
        for k, (n, idx) in enumerate(starts):
            top = lines[idx]["y"] - 8
            bottom = lines[starts[k + 1][1]]["y"] - 8 if k + 1 < len(starts) else H - int(0.03 * H)
            block = [l for l in lines if top <= l["y"] < bottom]
            text = "\n".join(l["text"] for l in block)
            qtype = guess_type(text)
            sm = SCORE_RE.search(text)
            score = float(sm.group(1)) if sm else {"choice": 5, "multi": 6, "fill": 5, "solve": 12}[qtype]
            bbox = [content_x0 / W, top / H, (content_x1 - content_x0) / W, (bottom - top) / H]
            regions.append({"page_no": pi, "qno": str(n), "kind": qtype if qtype != "multi" else "choice",
                            "bbox": [round(v, 5) for v in bbox], "extra": {}})
            questions.append({"qno": str(n), "qtype": qtype, "score": score,
                              "stem": re.sub(r"\s+", " ", text).strip()[:1500]})
        # 姓名栏
        for l in lines:
            if "姓名" in l["text"] and l["y"] < 0.25 * H:
                regions.append({"page_no": pi, "qno": "", "kind": "name",
                                "bbox": [round(v, 5) for v in [l["x"] / W, (l["y"] - 6) / H, min(0.35, (W - l["x"]) / W), (l["h"] + 14) / H]],
                                "extra": {}})
                break
    return regions, questions


# ---------------------------------------------------------------- 对齐
_orb = None


def _features(gray: np.ndarray):
    global _orb
    if _orb is None:
        _orb = cv2.ORB_create(nfeatures=6000, scaleFactor=1.2, nlevels=8)
    return _orb.detectAndCompute(gray, None)


def _prep(img: np.ndarray, width: int) -> tuple[np.ndarray, float]:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    k = width / gray.shape[1]
    return cv2.resize(gray, (width, int(gray.shape[0] * k)), interpolation=cv2.INTER_AREA), k


def align(student: np.ndarray, template: np.ndarray) -> tuple[np.ndarray | None, int, float]:
    """把学生页对齐到原卷页。返回（对齐后的图像，内点数，平均重投影误差）。"""
    work_w = 1400
    t_gray, kt = _prep(template, work_w)
    s_gray, ks = _prep(student, work_w)
    kp1, d1 = _features(s_gray)
    kp2, d2 = _features(t_gray)
    if d1 is None or d2 is None or len(kp1) < 20 or len(kp2) < 20:
        return None, 0, 1e9
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
    good = []
    for pair in matcher.knnMatch(d1, d2, k=2):
        if len(pair) == 2 and pair[0].distance < 0.78 * pair[1].distance:
            good.append(pair[0])
    if len(good) < 25:
        return None, len(good), 1e9
    src = np.float32([kp1[m.queryIdx].pt for m in good]) / ks
    dst = np.float32([kp2[m.trainIdx].pt for m in good]) / kt
    H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
    if H is None:
        return None, 0, 1e9
    inl = mask.ravel().astype(bool)
    proj = cv2.perspectiveTransform(src[inl].reshape(-1, 1, 2), H).reshape(-1, 2)
    err = float(np.mean(np.linalg.norm(proj - dst[inl], axis=1))) if inl.any() else 1e9
    h, w = template.shape[:2]
    warped = cv2.warpPerspective(student, H, (w, h), flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255))
    return warped, int(inl.sum()), err


def match_and_align(student: np.ndarray, templates: list[np.ndarray]) -> tuple[int, np.ndarray | None, int, float]:
    """在所有原卷页中找最匹配的一页并对齐。返回（页码，对齐图像，内点数，误差）。"""
    best = (0, None, 0, 1e9)
    for i, t in enumerate(templates, start=1):
        warped, inliers, err = align(student, t)
        if warped is not None and inliers > best[2]:
            best = (i, warped, inliers, err)
    return best


# ---------------------------------------------------------------- 笔迹提取
def _flatten(gray: np.ndarray) -> np.ndarray:
    """光照归一化：除以背景（大核模糊），消除阴影和亮度不均。"""
    bg = cv2.medianBlur(cv2.resize(gray, (0, 0), fx=0.25, fy=0.25), 21)
    bg = cv2.resize(bg, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_LINEAR)
    return np.clip(gray.astype(np.float32) / np.maximum(bg.astype(np.float32), 1) * 255, 0, 255).astype(np.uint8)


def ink_mask(student_aligned: np.ndarray, template: np.ndarray) -> np.ndarray:
    """学生笔迹掩码（255 = 笔迹）。"""
    s_gray = _flatten(cv2.cvtColor(student_aligned, cv2.COLOR_BGR2GRAY))
    t_gray = _flatten(cv2.cvtColor(template, cv2.COLOR_BGR2GRAY))
    printed = (t_gray < 200).astype(np.uint8) * 255
    printed = cv2.dilate(printed, np.ones((7, 7), np.uint8))       # 容忍几个像素的对齐误差
    dark = (s_gray < 165).astype(np.uint8) * 255
    ink = cv2.bitwise_and(dark, cv2.bitwise_not(printed))
    # 彩色笔迹（蓝笔、红笔）即使压在印刷字上也保留
    hsv = cv2.cvtColor(student_aligned, cv2.COLOR_BGR2HSV)
    colored = ((hsv[..., 1] > 70) & (hsv[..., 2] < 220)).astype(np.uint8) * 255
    ink = cv2.bitwise_or(ink, colored)
    ink = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(ink, 8)
    keep = np.zeros_like(ink)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= 12:
            keep[lab == i] = 255
    return keep


def page_ink_lines(mask: np.ndarray, bbox: list[float], min_px: int = 3) -> list[list[float]]:
    """在区域内按水平投影找出笔迹行，返回每行的页面比例坐标 [x, y, w, h]。"""
    H, W = mask.shape[:2]
    x0, y0 = int(bbox[0] * W), int(bbox[1] * H)
    x1, y1 = int((bbox[0] + bbox[2]) * W), int((bbox[1] + bbox[3]) * H)
    roi = mask[y0:y1, x0:x1]
    if roi.size == 0:
        return []
    rows = (roi > 0).sum(axis=1)
    on = rows >= min_px
    segs, start = [], None
    for i, v in enumerate(on):
        if v and start is None:
            start = i
        elif not v and start is not None:
            segs.append([start, i]); start = None
    if start is not None:
        segs.append([start, len(on)])
    merged: list[list[int]] = []
    gap = max(6, int(0.006 * H))
    for s in segs:
        if merged and s[0] - merged[-1][1] <= gap:
            merged[-1][1] = s[1]
        else:
            merged.append(s)
    out = []
    for a, b in merged:
        if b - a < max(6, int(0.004 * H)):
            continue
        cols = np.where((roi[a:b] > 0).any(axis=0))[0]
        if cols.size == 0:
            continue
        out.append([(x0 + cols[0]) / W, (y0 + a) / H, (cols[-1] - cols[0] + 1) / W, (b - a) / H])
    return out


def ink_only(img: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """只保留笔迹，其余变白（用于离线 OCR）。"""
    out = np.full_like(img, 255)
    out[mask > 0] = 0
    return out
