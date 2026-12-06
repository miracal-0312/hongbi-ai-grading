"""生成演示用的试卷和“学生答卷照片”（内容为虚构）。"""
from __future__ import annotations

import random

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .vision.sheet import FONT_PATHS

S = 8  # 像素/毫米，A4 = 1680 × 2376


def font(px: int):
    for p in FONT_PATHS:
        try:
            return ImageFont.truetype(p, px)
        except OSError:
            pass
    return ImageFont.load_default()


# B 类演示试卷：题干 + 预留作答空间（毫米）
B_PAPER = {
    "title": "高二数学周测（示例试卷）",
    "questions": [
        {"qno": 1, "lines": ["1．已知集合 A = {1, 2, 3}，B = {2, 3, 4}，则 A ∩ B =（    ）",
                             "A. {1}      B. {2, 3}      C. {1, 4}      D. {1, 2, 3, 4}"], "space": 6,
         "answer": "B", "qtype": "choice", "score": 5, "knowledge": "集合的运算"},
        {"qno": 2, "lines": ["2．函数 f(x) = 2x + 1 在 x = 3 处的函数值为（    ）",
                             "A. 5        B. 6        C. 7        D. 8"], "space": 6,
         "answer": "C", "qtype": "choice", "score": 5, "knowledge": "函数的概念"},
        {"qno": 3, "lines": ["3．计算：2³ + 1 = ________。"], "space": 10,
         "answer": "9", "qtype": "fill", "score": 5, "knowledge": "幂的运算"},
        {"qno": 4, "lines": ["4．等差数列首项为 2，公差为 3，则第 5 项为 ________。"], "space": 10,
         "answer": "14", "qtype": "fill", "score": 5, "knowledge": "等差数列"},
        {"qno": 5, "lines": ["5．（12分）解方程：3(x − 2) + 4 = 2x + 5。"], "space": 48,
         "answer": "x = 7", "qtype": "solve", "score": 12, "knowledge": "一元一次方程",
         "solution": ["解：去括号得 3x − 6 + 4 = 2x + 5", "移项得 3x − 2x = 5 + 6 − 4", "∴ x = 7", "答：x = 7"],
         "rubric": [{"point": "正确去括号", "score": 3}, {"point": "正确移项合并", "score": 5}, {"point": "求得 x = 7", "score": 4}]},
        {"qno": 6, "lines": ["6．（12分）一辆汽车 2.5 h 匀速行驶 180 km，求速度（km/h）。"], "space": 48,
         "answer": "72", "qtype": "solve", "score": 12, "knowledge": "函数的应用",
         "solution": ["解：v = s / t", "= 180 ÷ 2.5", "= 72（km/h）", "答：速度为 72 km/h"],
         "rubric": [{"point": "写出 v = s/t", "score": 4}, {"point": "代入计算", "score": 4}, {"point": "结果 72 km/h", "score": 4}]},
    ],
}

# 三名演示学生在 B 卷上的作答（行）
B_ANSWERS = {
    "李明": {1: ["B"], 2: ["C"], 3: ["9"], 4: ["14"], 5: ["3x - 6 + 4 = 2x + 5", "3x - 2x = 5 + 6 - 4", "x = 7"],
             6: ["v = s / t = 180 / 2.5", "v = 72"]},
    "王芳": {1: ["B"], 2: ["D"], 3: ["8"], 4: ["14"], 5: ["3x - 6 + 4 = 2x + 5", "3x - 2x = 5 - 6 + 4", "x = 3"],
             6: ["v = 180 x 2.5", "v = 450"]},
    "张伟": {1: ["A"], 2: ["C"], 3: ["9"], 4: ["17"], 5: ["3x - 2 + 4 = 2x + 5", "x = 3"], 6: []},
}


def render_b_paper(with_name: str | None = None, answers: dict | None = None, seed: int = 0) -> Image.Image:
    W, H = 210 * S, 297 * S
    im = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(im)
    ft, fq, fn = font(6 * S), font(int(4.2 * S)), font(int(3.8 * S))
    d.text((W // 2, 18 * S), B_PAPER["title"], font=ft, fill="black", anchor="mt")
    d.text((20 * S, 32 * S), "班级：__________    姓名：__________    得分：______", font=fn, fill="black")
    rnd = random.Random(seed)
    hand = font(int(5.2 * S))
    ink = (25, 45, 150)
    if with_name:
        d.text((86 * S, 29.5 * S), with_name, font=hand, fill=ink)
    y = 46.0
    for q in B_PAPER["questions"]:
        for ln in q["lines"]:
            d.text((20 * S, y * S), ln, font=fq, fill="black")
            y += 7.5
        lines = (answers or {}).get(q["qno"], [])
        if q["qtype"] == "choice" and lines:
            # 选择题：写在第一行末尾的括号里
            d.text((157 * S if q["qno"] == 1 else 139 * S, (y - 15.6) * S), lines[0], font=hand, fill=ink)
        else:
            ay = y + 1
            for ln in lines:
                d.text(((30 + rnd.uniform(-2, 2)) * S, ay * S), ln, font=hand, fill=ink)
                ay += 9
        y += q["space"]
    return im


def photo(im: Image.Image, seed: int = 0, strength: float = 1.0, rotate180: bool = False) -> np.ndarray:
    """模拟手机拍照：透视变形、轻微旋转、阴影、噪声、JPEG。"""
    rnd = random.Random(seed)
    img = cv2.cvtColor(np.asarray(im.convert("RGB")), cv2.COLOR_RGB2BGR)
    h, w = img.shape[:2]
    pad = int(0.06 * w)
    canvas = np.full((h + 2 * pad, w + 2 * pad, 3), (120, 130, 140), np.uint8)
    canvas[pad:pad + h, pad:pad + w] = img
    H2, W2 = canvas.shape[:2]
    j = lambda: rnd.uniform(-1, 1) * 0.035 * w * strength  # noqa: E731
    src = np.float32([[pad, pad], [pad + w, pad], [pad, pad + h], [pad + w, pad + h]])
    dst = np.float32([[pad + j(), pad + j()], [pad + w + j(), pad + j()], [pad + j(), pad + h + j()], [pad + w + j(), pad + h + j()]])
    M = cv2.getPerspectiveTransform(src, dst)
    out = cv2.warpPerspective(canvas, M, (W2, H2), borderValue=(120, 130, 140))
    # 阴影
    grad = np.linspace(1.0, 0.78 + 0.1 * rnd.random(), W2, dtype=np.float32)[None, :, None]
    out = np.clip(out.astype(np.float32) * grad + rnd.uniform(-8, 8), 0, 255)
    out = np.clip(out + np.random.default_rng(seed).normal(0, 3, out.shape), 0, 255).astype(np.uint8)
    out = cv2.resize(out, (int(W2 * 0.85), int(H2 * 0.85)), interpolation=cv2.INTER_AREA)
    if rotate180:
        out = cv2.rotate(out, cv2.ROTATE_180)
    return out


def fill_sheet(page: Image.Image, regions: list[dict], page_no: int, student_no: str, choices: dict, texts: dict,
               name: str = "", seed: int = 0) -> Image.Image:
    """在 A 类答题卡上填涂学号、选择题，并在作答框内书写。"""
    im = page.convert("RGB")
    d = ImageDraw.Draw(im)
    W, Hh = im.size
    pencil = (55, 55, 60)
    ink = (25, 45, 150)
    rnd = random.Random(seed)
    hand = font(int(W / 210 * 4.6))

    def bub(b):
        x, y, w, h = b
        d.rectangle([x * W + 2, y * Hh + 2, (x + w) * W - 2, (y + h) * Hh - 2], fill=pencil)

    for r in regions:
        if r["page_no"] != page_no:
            continue
        if r["kind"] == "student_id":
            for c, ch in enumerate(student_no):
                if ch.isdigit():
                    bub(r["extra"]["digits"][c][int(ch)])
        elif r["kind"] == "name" and name:
            x, y, w, h = r["bbox"]
            d.text((x * W + 6 * W / 210, y * Hh + 1 * Hh / 297), name, font=hand, fill=ink)
        elif r["kind"] == "choice" and r["qno"] in choices:
            for L in choices[r["qno"]]:
                bub(r["extra"]["bubbles"]["ABCD".index(L)])
        elif r["kind"] in ("fill", "solve") and r["qno"] in texts:
            x, y, w, h = r["bbox"]
            ty = y * Hh + (1.5 if r["kind"] == "fill" else 8) * Hh / 297 + (4 if r["kind"] == "fill" else 0)
            for ln in texts[r["qno"]]:
                d.text((x * W + (14 + rnd.uniform(-1, 1)) * W / 210, ty), ln, font=hand, fill=ink)
                ty += 8.5 * Hh / 297
    return im
