"""读取上传文件：图片或 PDF → OpenCV 图像（BGR）列表；保存图片。"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from ..config import settings


MAX_PDF_PAGES = 200
MAX_IMAGE_SIDE = 12000
MAX_IMAGE_PIXELS = 40_000_000


def _check_img_bounds(img: np.ndarray, filename: str) -> np.ndarray:
    h, w = img.shape[:2]
    if h <= 0 or w <= 0 or h > MAX_IMAGE_SIDE or w > MAX_IMAGE_SIDE or h * w > MAX_IMAGE_PIXELS:
        raise ValueError(f"图片分辨率过大（{w}×{h}），超过安全上限：{filename}")
    return img


def load_pages(data: bytes, filename: str) -> list[np.ndarray]:
    name = filename.lower()
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        return _pdf_pages(data)
    arr = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法读取图片：{filename}（支持 JPG / PNG / PDF）")
    return [_check_img_bounds(img, filename)]


def _pdf_pages(data: bytes) -> list[np.ndarray]:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    if len(pdf) > MAX_PDF_PAGES:
        raise ValueError(f"单个 PDF 最多支持 {MAX_PDF_PAGES} 页（当前 {len(pdf)} 页），请拆分后上传")
    out = []
    scale = settings.render_dpi / 72
    for i in range(len(pdf)):
        pil = pdf[i].render(scale=scale).to_pil().convert("RGB")
        img = cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)
        out.append(_check_img_bounds(img, f"PDF 第 {i + 1} 页"))
    return out


def save_jpg(img: np.ndarray, path: Path, quality: int = 88) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("图片保存失败")
    path.write_bytes(buf.tobytes())


def read_img(path: Path) -> np.ndarray:
    img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法读取 {path}")
    return img


def quality_issues(img: np.ndarray) -> list[str]:
    """拍照质量检测：模糊、过暗、过亮。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (0, 0), fx=1000 / max(gray.shape), fy=1000 / max(gray.shape))
    issues = []
    if cv2.Laplacian(small, cv2.CV_64F).var() < 25:
        issues.append("图片模糊")
    m = float(small.mean())
    if m < 90:
        issues.append("光线过暗")
    elif m > 250:
        issues.append("过曝或空白页")
    return issues


def crop_norm(img: np.ndarray, bbox: list[float], pad: float = 0.0) -> np.ndarray:
    h, w = img.shape[:2]
    x, y, bw, bh = bbox
    x0 = max(0, int((x - pad) * w)); y0 = max(0, int((y - pad) * h))
    x1 = min(w, int((x + bw + pad) * w)); y1 = min(h, int((y + bh + pad) * h))
    return img[y0:y1, x0:x1]


def to_jpeg_b64(img: np.ndarray, max_side: int = 1400) -> str:
    import base64

    h, w = img.shape[:2]
    k = min(1.0, max_side / max(h, w))
    if k < 1:
        img = cv2.resize(img, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return base64.b64encode(buf.tobytes()).decode()
