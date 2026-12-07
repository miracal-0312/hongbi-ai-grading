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


def watermark(im: Image.Image, text: str) -> Image.Image:
    """查看人水印（v1.1 T22）：姓名与日期，半透明斜向平铺。"""
    if not text:
        return im
    W, H = im.size
    f = _font(max(18, int(W / 28)))
    tile = Image.new("RGBA", (int(W / 2.6), int(W / 5.2)), (0, 0, 0, 0))
    ImageDraw.Draw(tile).text((tile.width // 2, tile.height // 2), text, font=f, fill=(120, 120, 120, 95), anchor="mm")
    tile = tile.rotate(24, expand=True)
    layer = Image.new("RGBA", im.size, (0, 0, 0, 0))
    for row, y in enumerate(range(0, H, tile.height)):
        for x in range((row % 2) * tile.width // 2, W, tile.width):
            layer.paste(tile, (x, y), tile)
    return Image.alpha_composite(im.convert("RGBA"), layer).convert("RGB")


def submission_pdf(sid: int, wm: str = "") -> bytes:
    sub = db.one("SELECT * FROM submissions WHERE id=?", sid)
    items = db.q("SELECT marks FROM items WHERE submission_id=?", sid)
    marks = [m for it in items for m in (it["marks"] or [])]
    pages = []
    for p in sub["pages"]:
        img = Image.open(db.file_abs(p["image"]))
        header = f"{sub['total']:g} / {sub['max_total']:g}" if p is sub["pages"][0] and sub["total"] is not None else ""
        pages.append(watermark(draw_marks(img, [m for m in marks if m["page_no"] == p["page_no"]], header), wm))
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:], resolution=200)
    return buf.getvalue()


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    out: list[str] = []
    for para in str(text or "").splitlines() or [""]:
        cur = ""
        for ch in para:
            test = cur + ch
            if draw.textlength(test, font=font) > max_w and cur:
                out.append(cur)
                cur = ch
            else:
                cur = test
        out.append(cur)
    return out


def wrong_book_pdf(title: str, subtitle: str, wrong_items: list[dict], with_answer: bool = False) -> bytes:
    """将错题列表排版为 A4 可打印错题本 PDF（支持空白重做版与含答案解析版）。"""
    W, H = 1654, 2339  # A4 @ 200 DPI
    margin = 110
    content_w = W - margin * 2
    f_title = _font(44)
    f_sub = _font(26)
    f_head = _font(28)
    f_body = _font(25)
    f_small = _font(22)

    pages: list[Image.Image] = []

    def new_page(first: bool = False):
        im = Image.new("RGB", (W, H), (255, 255, 255))
        d = ImageDraw.Draw(im)
        y = margin
        if first:
            d.text((margin, y), title, font=f_title, fill=(28, 32, 36))
            y += 62
            d.text((margin, y), subtitle, font=f_sub, fill=(100, 108, 115))
            y += 42
            d.line([(margin, y), (W - margin, y)], fill=(214, 40, 30), width=4)
            y += 32
        else:
            d.text((margin, y - 40), f"{title}（续）", font=f_small, fill=(120, 126, 132))
            d.line([(margin, y - 6), (W - margin, y - 6)], fill=(220, 224, 228), width=2)
            y += 18
        pages.append(im)
        return im, d, y

    im, d, y = new_page(first=True)

    for idx, w in enumerate(wrong_items, start=1):
        meta = f"{idx}. [{w.get('subject') or '综合'}] {w.get('exam') or ''} · 第 {w.get('qno')} 题（原得分 {w.get('score')}/{w.get('max_score')}）"
        stem_lines = _wrap_text(d, w.get("stem") or "（无题干文字，请结合原试卷查看）", f_body, content_w - 20)
        extra_lines: list[tuple[str, tuple]] = []
        if w.get("knowledge"):
            extra_lines.append((f"知识点：{w['knowledge']}", (80, 92, 105)))
        if with_answer:
            if w.get("answer"):
                extra_lines.append((f"正确答案：{w['answer']}", (24, 128, 56)))
            if w.get("student_answer"):
                extra_lines.append((f"当时作答：{w['student_answer']}", (190, 48, 38)))
            for sline in (w.get("solution") or []):
                for wl in _wrap_text(d, str(sline), f_small, content_w - 30):
                    extra_lines.append((f"  {wl}", (45, 52, 60)))
            if w.get("thinking"):
                for wl in _wrap_text(d, f"解题思路：{w['thinking']}", f_small, content_w - 20):
                    extra_lines.append((wl, (60, 70, 82)))
            if w.get("pitfalls"):
                for wl in _wrap_text(d, f"易错点：{w['pitfalls']}", f_small, content_w - 20):
                    extra_lines.append((wl, (165, 65, 25)))
            if w.get("feedback"):
                for wl in _wrap_text(d, f"老师评语：{w['feedback']}", f_small, content_w - 20):
                    extra_lines.append((wl, (165, 40, 30)))

        need_h = 46 + len(stem_lines) * 34 + len(extra_lines) * 30 + (220 if not with_answer else 40)
        if y + need_h > H - margin:
            im, d, y = new_page(first=False)

        d.text((margin, y), meta, font=f_head, fill=(28, 32, 36))
        y += 42
        for sl in stem_lines:
            d.text((margin + 12, y), sl, font=f_body, fill=(40, 44, 48))
            y += 34
        for txt, col in extra_lines:
            d.text((margin + 12, y), txt, font=f_small, fill=col)
            y += 30
        if not with_answer:
            # 空白重做区（4 条书写辅助线）
            y += 14
            for _ in range(4):
                y += 44
                d.line([(margin + 12, y), (W - margin - 12, y)], fill=(215, 220, 225), width=2)
            y += 22
        else:
            y += 18
        d.line([(margin, y), (W - margin, y)], fill=(235, 237, 240), width=2)
        y += 22

    # 页脚页码
    total_p = len(pages)
    for pi, pim in enumerate(pages, start=1):
        pd = ImageDraw.Draw(pim)
        pd.text((W // 2, H - 64), f"第 {pi} / {total_p} 页", font=f_small, fill=(135, 142, 148), anchor="mm")

    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:], resolution=200)
    return buf.getvalue()
