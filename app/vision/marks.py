"""A 类答题卡框内的笔迹行检测（答题卡框内本来是空白，只需去掉边框和题号）。"""
from __future__ import annotations

import cv2
import numpy as np

from .paper import page_ink_lines


def box_ink_mask(canon: np.ndarray, bbox: list[float], s_mm: float, page_w_mm: float = 210, page_h_mm: float = 297) -> np.ndarray:
    """整页大小的掩码，只在 bbox 内部（去掉 1.2mm 边框和左上角题号）标出深色笔迹。"""
    gray = cv2.cvtColor(canon, cv2.COLOR_BGR2GRAY)
    H, W = gray.shape
    mask = np.zeros_like(gray)
    x, y, w, h = bbox
    inset_x, inset_y = 1.2 / page_w_mm, 1.2 / page_h_mm
    x0, y0 = int((x + inset_x) * W), int((y + inset_y) * H)
    x1, y1 = int((x + w - inset_x) * W), int((y + h - inset_y) * H)
    roi = gray[y0:y1, x0:x1]
    dark = (roi < 150).astype(np.uint8) * 255
    # 去掉题号（左上角约 9mm × 6mm）
    lx, ly = int(9 / page_w_mm * W), int(6 / page_h_mm * H)
    dark[:ly, :lx] = 0
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    mask[y0:y1, x0:x1] = dark
    return mask


def box_ink_lines(canon: np.ndarray, bbox: list[float], s_mm: float) -> tuple[np.ndarray, list[list[float]]]:
    mask = box_ink_mask(canon, bbox, s_mm)
    return mask, page_ink_lines(mask, bbox)
