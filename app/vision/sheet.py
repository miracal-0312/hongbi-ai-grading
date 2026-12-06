"""A 类：标准答题卡。

- 生成答题卡（A4，四角定位块 + 每页二维码 + 学号涂卡 + 选择题涂卡 + 填空/解答作答框）
- 识别：定位块 → 透视矫正到标准尺寸 → 二维码（页码/学号）→ 学号涂卡 → 选择题涂卡（OMR）

版式单位为毫米。标准化后的页面为 210mm × 297mm，按 CANON_S 像素/毫米渲染。
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

PAGE_W, PAGE_H = 210.0, 297.0
CANON_S = 8.0              # 标准化页面：8 像素/毫米 → 1680 × 2376
PRINT_S = 12.0             # 打印用：12 像素/毫米 ≈ 305 dpi
MARK = 6.0                 # 定位块边长
MARK_POS = [(8, 8), (196, 8), (8, 283), (196, 283)]           # 左上、右上、左下、右下（左上角坐标）
MARK_CENTERS = [(x + MARK / 2, y + MARK / 2) for x, y in MARK_POS]
QR_BOX = (170.0, 17.0, 22.0)                                   # x, y, size
CONTENT_X0, CONTENT_X1 = 20.0, 190.0
ID_DIGITS = 6
OPTIONS = "ABCD"

FONT_PATHS = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "C:/Windows/Fonts/msyh.ttc",
]


def _font(size_px: int) -> ImageFont.FreeTypeFont:
    for p in FONT_PATHS:
        try:
            return ImageFont.truetype(p, size_px)
        except OSError:
            continue
    return ImageFont.load_default()


def norm(x: float, y: float, w: float, h: float) -> list[float]:
    return [round(x / PAGE_W, 5), round(y / PAGE_H, 5), round(w / PAGE_W, 5), round(h / PAGE_H, 5)]


# ---------------------------------------------------------------- 版式
@dataclass
class Layout:
    """choice：单选题数；multi：多选题数；fill：填空题数；solve：每道解答题作答框高度（毫米）。
    题号按 单选 → 多选 → 填空 → 解答 顺序连续编号（与新高考数学卷一致）。"""
    choice: int = 8
    multi: int = 3
    fill: int = 3
    solve: tuple = (60, 70, 70, 80, 80)
    title: str = "答题卡"

    @classmethod
    def from_dict(cls, d: dict) -> "Layout":
        choice = int(d.get("choice", 8))
        multi = int(d.get("multi", 3))
        fill = int(d.get("fill", 3))
        raw_solve = d.get("solve", (60, 70, 70, 80, 80))
        if not isinstance(raw_solve, (list, tuple)):
            raise ValueError("解答题高度配置格式错误")
        solve = tuple(int(x) for x in raw_solve)
        if not (0 <= choice <= 60) or not (0 <= multi <= 40) or not (0 <= fill <= 40):
            raise ValueError("答题卡题量超出允许范围（单选≤60、多选≤40、填空≤40）")
        if len(solve) > 30 or any(not (10 <= h <= 240) for h in solve):
            raise ValueError("解答题数量不能超过 30 题，单题作答框高度需在 10~240mm 之间")
        return cls(
            choice=choice, multi=multi, fill=fill,
            solve=solve, title=str(d.get("title", "答题卡")).strip()[:80] or "答题卡",
        )


def build_regions(lay: Layout) -> tuple[int, list[dict], list[dict]]:
    """计算版式。返回（页数，区域列表，题目骨架）。区域 bbox 为页面比例坐标。"""
    regions: list[dict] = []
    questions: list[dict] = []
    # 学号涂卡（第 1 页）
    id_x, id_y, col_w, row_h = 22.0, 52.0, 7.0, 4.6
    digits = []
    for c in range(ID_DIGITS):
        bubbles = []
        for r in range(10):
            cx, cy = id_x + c * col_w + 3.5, id_y + 8 + r * row_h + 2
            bubbles.append(norm(cx - 2.0, cy - 1.3, 4.0, 2.6))
        digits.append(bubbles)
    regions.append({"page_no": 1, "qno": "", "kind": "student_id",
                    "bbox": norm(id_x - 2, id_y - 2, ID_DIGITS * col_w + 4, 8 + 10 * row_h + 4),
                    "extra": {"digits": digits}})
    regions.append({"page_no": 1, "qno": "", "kind": "name", "bbox": norm(32, 30, 70, 9), "extra": {}})

    qn = 0
    # 选择题：每组 5 题，每行 4 组
    y0 = 120.0
    nchoice = lay.choice + lay.multi
    for i in range(nchoice):
        qn += 1
        g, r = divmod(i, 5)
        gx = CONTENT_X0 + (g % 4) * 43.0
        gy = y0 + (g // 4) * 36.0 + r * 6.0
        bubbles = [norm(gx + 9 + k * 8 - 2.5, gy - 1.6, 5.0, 3.2) for k in range(4)]
        multi = i >= lay.choice
        regions.append({"page_no": 1, "qno": str(qn), "kind": "choice",
                        "bbox": norm(gx, gy - 3, 41, 6), "extra": {"bubbles": bubbles, "label_mm": [gx, gy]}})
        questions.append({"qno": str(qn), "qtype": "multi" if multi else "choice", "score": 6 if multi else 5})
    groups = (nchoice + 4) // 5
    y = y0 + ((groups + 3) // 4) * 36.0 - 4 if nchoice else 100.0

    # 填空题
    y += 6
    for _ in range(lay.fill):
        qn += 1
        regions.append({"page_no": 1, "qno": str(qn), "kind": "fill", "bbox": norm(CONTENT_X0, y, CONTENT_X1 - CONTENT_X0, 13)})
        questions.append({"qno": str(qn), "qtype": "fill", "score": 5})
        y += 15

    # 解答题（可能跨页）
    page = 1
    y += 6
    for h in lay.solve:
        qn += 1
        if y + h > 279:
            page += 1
            y = 44.0
        regions.append({"page_no": page, "qno": str(qn), "kind": "solve", "bbox": norm(CONTENT_X0, y, CONTENT_X1 - CONTENT_X0, h)})
        questions.append({"qno": str(qn), "qtype": "solve", "score": 12})
        y += h + 4
    return page, regions, questions


# ---------------------------------------------------------------- 绘制
def _qr_image(text: str, size_px: int) -> Image.Image:
    q = cv2.QRCodeEncoder.create().encode(text)
    q = cv2.resize(q, (size_px, size_px), interpolation=cv2.INTER_NEAREST)
    return Image.fromarray(q).convert("L")


def qr_text(exam_id: int, page_no: int, student_no: str = "") -> str:
    return f"HB:{exam_id}:{page_no}:{student_no}"


def render_pages(lay: Layout, exam_id: int, s: float = PRINT_S, student: dict | None = None) -> list[Image.Image]:
    """渲染答题卡。student 不为空时，在二维码中写入学号，并在姓名栏印上姓名。"""
    npages, regions, _ = build_regions(lay)
    W, H = int(PAGE_W * s), int(PAGE_H * s)
    px = lambda v: int(round(v * s))  # noqa: E731
    f_title, f_text, f_small, f_tiny = _font(px(6)), _font(px(3.6)), _font(px(3)), _font(px(2.4))
    pages = []
    for p in range(1, npages + 1):
        im = Image.new("L", (W, H), 255)
        d = ImageDraw.Draw(im)
        for x, y in MARK_POS:
            d.rectangle([px(x), px(y), px(x + MARK), px(y + MARK)], fill=0)
        qx, qy, qs = QR_BOX
        sno = (student or {}).get("student_no", "")
        im.paste(_qr_image(qr_text(exam_id, p, sno), px(qs)), (px(qx), px(qy)))
        d.text((px(qx + qs / 2), px(qy + qs + 1.5)), f"第 {p}/{npages} 页", font=f_tiny, fill=0, anchor="mt")
        if p == 1:
            d.text((W // 2 - px(12), px(22)), lay.title, font=f_title, fill=0, anchor="mt")
            d.text((px(CONTENT_X0), px(32)), "姓名", font=f_text, fill=0)
            d.line([px(32), px(37.5), px(100), px(37.5)], fill=0, width=2)
            if student:
                d.text((px(36), px(32)), student.get("name", ""), font=f_text, fill=0)
            d.text((px(104), px(32)), "班级", font=f_text, fill=0)
            d.line([px(116), px(37.5), px(160), px(37.5)], fill=0, width=2)
            d.text((px(CONTENT_X0), px(44)), "学号（填涂）", font=f_small, fill=0)
            d.text((px(78), px(52)),
                   "注意事项：\n1. 选择题用 2B 铅笔把对应选项涂满涂黑。\n2. 非选择题用黑色或蓝色笔在对应框内作答，\n    超出答题框的作答无效。\n3. 保持卡面清洁，不要折叠。",
                   font=f_small, fill=0, spacing=px(1.6))
            d.text((px(78), px(84)), "正确填涂：把选项方框完整涂黑", font=f_small, fill=0)
        else:
            d.text((px(CONTENT_X0), px(22)), f"{lay.title}（续）", font=f_text, fill=0)
        for r in regions:
            if r["page_no"] != p:
                continue
            x, y, w, h = (r["bbox"][0] * PAGE_W, r["bbox"][1] * PAGE_H, r["bbox"][2] * PAGE_W, r["bbox"][3] * PAGE_H)
            if r["kind"] == "student_id":
                d.rectangle([px(x), px(y), px(x + w), px(y + h)], outline=0, width=2)
                for c, col in enumerate(r["extra"]["digits"]):
                    bx = col[0][0] * PAGE_W
                    d.rectangle([px(bx - 0.5), px(y + 2.5), px(bx + 4.5), px(y + 8)], outline=0, width=1)
                    for k, b in enumerate(col):
                        ex, ey, ew, eh = b[0] * PAGE_W, b[1] * PAGE_H, b[2] * PAGE_W, b[3] * PAGE_H
                        d.ellipse([px(ex), px(ey), px(ex + ew), px(ey + eh)], outline=90, width=1)
                        d.text((px(ex + ew / 2), px(ey + eh / 2)), str(k), font=f_tiny, fill=110, anchor="mm")
            elif r["kind"] == "choice":
                lx, ly = r["extra"]["label_mm"]
                d.text((px(lx + 6), px(ly)), f"{r['qno']}", font=f_small, fill=0, anchor="rm")
                for k, b in enumerate(r["extra"]["bubbles"]):
                    ex, ey, ew, eh = b[0] * PAGE_W, b[1] * PAGE_H, b[2] * PAGE_W, b[3] * PAGE_H
                    d.rectangle([px(ex), px(ey), px(ex + ew), px(ey + eh)], outline=90, width=1)
                    d.text((px(ex + ew / 2), px(ey + eh / 2)), OPTIONS[k], font=f_tiny, fill=110, anchor="mm")
            elif r["kind"] in ("fill", "solve"):
                d.rectangle([px(x), px(y), px(x + w), px(y + h)], outline=0, width=2)
                d.text((px(x + 1.5), px(y + 1.2)), f"{r['qno']}.", font=f_small, fill=0)
        if p == 1:
            ch = [r for r in regions if r["kind"] == "choice"]
            if ch:
                top = min(r["bbox"][1] for r in ch) * PAGE_H
                d.text((px(CONTENT_X0), px(top - 7)), "选择题", font=f_small, fill=0)
            fl = [r for r in regions if r["kind"] == "fill"]
            if fl:
                d.text((px(CONTENT_X0), px(fl[0]["bbox"][1] * PAGE_H - 5)), "填空题", font=f_small, fill=0)
            sv = [r for r in regions if r["kind"] == "solve" and r["page_no"] == 1]
            if sv:
                d.text((px(CONTENT_X0), px(sv[0]["bbox"][1] * PAGE_H - 5)), "解答题", font=f_small, fill=0)
        pages.append(im)
    return pages


def pages_to_pdf(pages: list[Image.Image]) -> bytes:
    import io

    buf = io.BytesIO()
    rgb = [p.convert("RGB") for p in pages]
    rgb[0].save(buf, "PDF", save_all=True, append_images=rgb[1:], resolution=PRINT_S * 25.4)
    return buf.getvalue()


# ---------------------------------------------------------------- 识别
def find_markers(img: np.ndarray) -> np.ndarray | None:
    """找四角定位块中心，返回按 左上、右上、左下、右下 排列的 4×2 数组。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    h, w = gray.shape
    scale = 1600 / max(h, w)
    small = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (3, 3), 0)
    # 自适应阈值：不受背景（桌面、阴影）和整体亮度影响
    bw = cv2.adaptiveThreshold(small, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 61, 25)
    contours, _ = cv2.findContours(bw, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    sh, sw = small.shape
    area_img = sh * sw
    cands = []
    for c in contours:
        a = cv2.contourArea(c)
        if a < area_img * 0.00015 or a > area_img * 0.004:
            continue
        x, y, cw, ch = cv2.boundingRect(c)
        if not 0.6 < cw / max(ch, 1) < 1.6:
            continue
        hull = cv2.convexHull(c)
        if a / max(cv2.contourArea(hull), 1) < 0.9:
            continue
        roi = bw[y:y + ch, x:x + cw]
        if roi.mean() / 255 < 0.82:          # 实心块（排除二维码定位图案等空心方块）
            continue
        m = cv2.moments(c)
        cands.append((m["m10"] / m["m00"], m["m01"] / m["m00"], a))
    if len(cands) < 4:
        return None
    corners = [(0, 0), (sw, 0), (0, sh), (sw, sh)]
    picked = []
    for cx, cy in corners:
        best = min(cands, key=lambda t: (t[0] - cx) ** 2 + (t[1] - cy) ** 2)
        picked.append(best)
    if len({(p[0], p[1]) for p in picked}) < 4:
        return None
    areas = [p[2] for p in picked]
    if max(areas) > 3.5 * min(areas):
        return None
    pts = np.array([[p[0] / scale, p[1] / scale] for p in picked], dtype=np.float32)
    # 定位块应分布在四个角附近（各自离对应角不超过 40% 的边长）
    for (cx, cy), (px_, py_) in zip([(0, 0), (w, 0), (0, h), (w, h)], pts):
        if abs(px_ - cx) > 0.4 * w or abs(py_ - cy) > 0.4 * h:
            return None
    return pts


def warp_to_canon(img: np.ndarray, pts: np.ndarray) -> np.ndarray:
    dst = np.array([[x * CANON_S, y * CANON_S] for x, y in MARK_CENTERS], dtype=np.float32)
    H, _ = cv2.findHomography(pts, dst)
    return cv2.warpPerspective(img, H, (int(PAGE_W * CANON_S), int(PAGE_H * CANON_S)),
                               flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255))


def read_qr(img: np.ndarray, region_mm: tuple | None = None) -> str:
    """读取二维码。region_mm 为标准化页面上的搜索区域（毫米），为空时整页搜索。"""
    roi = img
    if region_mm is not None:
        x, y, s = region_mm
        pad = 6
        roi = img[int((y - pad) * CANON_S):int((y + s + pad) * CANON_S), int((x - pad) * CANON_S):int((x + s + pad) * CANON_S)]
    for det in (cv2.QRCodeDetectorAruco(), cv2.QRCodeDetector()):
        try:
            txt = det.detectAndDecode(roi)[0]
        except cv2.error:
            txt = ""
        if txt:
            return txt
    return ""


def parse_qr(txt: str) -> dict | None:
    parts = txt.split(":")
    if len(parts) >= 3 and parts[0] == "HB":
        try:
            return {"exam_id": int(parts[1]), "page_no": int(parts[2]), "student_no": parts[3] if len(parts) > 3 else ""}
        except ValueError:
            return None
    return None


def normalize_sheet(img: np.ndarray) -> tuple[np.ndarray | None, dict | None, str]:
    """定位 → 矫正 → 读二维码（自动处理倒置）。返回（标准化图像，二维码信息，错误信息）。"""
    pts = find_markers(img)
    if pts is None:
        return None, None, "找不到答题卡四角定位块"
    canon = warp_to_canon(img, pts)
    info = parse_qr(read_qr(canon, QR_BOX))
    if info is None:
        rot = cv2.rotate(canon, cv2.ROTATE_180)
        info_r = parse_qr(read_qr(rot, QR_BOX))
        if info_r is not None:
            return rot, info_r, ""
        info = parse_qr(read_qr(canon))
    return canon, info, ""


def fill_ratio(gray: np.ndarray, bbox: list[float], inset: float = 0.22) -> float:
    """气泡内部的涂黑比例（去掉边缘印刷线）。"""
    h, w = gray.shape
    x, y, bw, bh = bbox
    x0, y0 = int((x + bw * inset) * w), int((y + bh * inset) * h)
    x1, y1 = int((x + bw * (1 - inset)) * w), int((y + bh * (1 - inset)) * h)
    roi = gray[y0:y1, x0:x1]
    if roi.size == 0:
        return 0.0
    return float((roi < 150).mean())


FILLED, AMBIG = 0.45, 0.22


def read_choice(gray: np.ndarray, bubbles: list[list[float]]) -> tuple[str, bool, list[float]]:
    """返回（选中的选项字母，是否存疑，各选项涂黑比例）。"""
    ratios = [fill_ratio(gray, b) for b in bubbles]
    sel = "".join(OPTIONS[i] for i, r in enumerate(ratios) if r >= FILLED)
    ambiguous = any(AMBIG <= r < FILLED for r in ratios)
    return sel, ambiguous, ratios


def read_student_id(gray: np.ndarray, digits: list[list[list[float]]]) -> tuple[str, bool]:
    out, ok = "", True
    for col in digits:
        ratios = [fill_ratio(gray, b) for b in col]
        order = sorted(range(10), key=lambda i: -ratios[i])
        best, second = ratios[order[0]], ratios[order[1]]
        if best >= FILLED and second < AMBIG:
            out += str(order[0])
        else:
            out += "?"
            ok = False
    return out, ok
