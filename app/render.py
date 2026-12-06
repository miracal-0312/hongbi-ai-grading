"""把批红标注画到答卷图片上，导出 PDF（网页端用 SVG 叠加显示，导出时在这里合成）。"""
from __future__ import annotations

import io

from PIL import Image, ImageDraw

from . import db
from .vision.sheet import _font

RED = (214, 40, 30)


def draw_marks(img: Image.Image, marks: list[dict], header: str = "") -> Image.Image:
    im = img.convert("RGB")
    d = ImageDraw.Draw(im)
    W, H = im.size
    u = W / 210  # 1 毫米对应的像素
    f_score, f_text, f_head = _font(int(7 * u)), _font(int(3.6 * u)), _font(int(9 * u))
    lw = max(2, int(0.6 * u))
    for m in marks:
        x, y = m["x"] * W, m["y"] * H
        s = 3.2 * u
        t = m["type"]
        if t == "check":
            d.line([(x - s, y), (x - s * 0.3, y + s * 0.8), (x + s * 1.2, y - s)], fill=RED, width=lw)
        elif t == "half":
            d.line([(x - s, y), (x - s * 0.3, y + s * 0.8), (x + s * 1.2, y - s)], fill=RED, width=lw)
            d.line([(x + s * 0.1, y - s * 0.6), (x + s * 0.9, y + s * 0.4)], fill=RED, width=lw)
        elif t == "cross":
            d.line([(x - s, y - s), (x + s, y + s)], fill=RED, width=lw)
            d.line([(x - s, y + s), (x + s, y - s)], fill=RED, width=lw)
        elif t == "score":
            d.text((x, y), m.get("text", ""), font=f_score, fill=RED, anchor="ra")
        elif t == "text":
            d.text((x, y), m.get("text", ""), font=f_text, fill=RED, anchor="lm")
        elif t == "wave":
            w = m["w"] * W
            pts, k, step = [], 0, 1.6 * u
            while k * step <= w:
                pts.append((x + k * step, y + (0.8 * u if k % 2 else 0)))
                k += 1
            if len(pts) > 1:
                d.line(pts, fill=RED, width=max(1, lw - 1))
    if header:
        d.text((int(20 * u), int(9 * u)), header, font=f_head, fill=RED)
    return im


def submission_pdf(sid: int) -> bytes:
    sub = db.one("SELECT * FROM submissions WHERE id=?", sid)
    items = db.q("SELECT marks FROM items WHERE submission_id=?", sid)
    marks = [m for it in items for m in (it["marks"] or [])]
    pages = []
    for p in sub["pages"]:
        img = Image.open(db.file_abs(p["image"]))
        header = f"{sub['total']:g} / {sub['max_total']:g}" if p is sub["pages"][0] and sub["total"] is not None else ""
        pages.append(draw_marks(img, [m for m in marks if m["page_no"] == p["page_no"]], header))
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:], resolution=200)
    return buf.getvalue()
