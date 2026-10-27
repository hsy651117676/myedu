# myedu/main/views/archives/image/ocr_preprocess.py
"""
OCR 图像预处理：纠偏 + V通道OTSU二值化（自然去公章）

【业务语义 · 必须先读，再判断代码】
- V 通道 + OTSU 二值化是为了"自然去公章"，这是设计，不要改成常规灰度二值化。
- 纠偏角度超 30° 跳过，是避免误转，不要改阈值。
"""

import cv2
import numpy as np
import logging

logger = logging.getLogger(__name__)


def deskew(image, max_angle=30, max_side=1500):
    """检测文字倾斜角度并旋转矫正。大图先缩放测角以提速。"""
    if image is None:
        return image

    h, w = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image

    # 缩放到 max_side 以内再测角度
    scale = min(1.0, max_side / float(max(h, w) or 1))
    small = (
        cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        if scale < 1.0
        else gray
    )

    _, binary = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(binary > 0))
    if len(coords) < 100:
        return image

    rect = cv2.minAreaRect(coords.astype(np.float32))
    angle = rect[-1]
    if angle < -45:
        angle = 90 + angle

    if abs(angle) < 0.5:
        return image
    if abs(angle) > max_angle:
        logger.debug(f"倾斜角度 {angle:.1f}° 超出阈值 {max_angle}°，跳过纠偏")
        return image

    logger.debug(f"检测到倾斜 {angle:.1f}°，执行纠偏")
    center = (w // 2, h // 2)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)

    cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
    new_w = int(h * sin + w * cos)
    new_h = int(h * cos + w * sin)
    matrix[0, 2] += new_w / 2 - center[0]
    matrix[1, 2] += new_h / 2 - center[1]

    return cv2.warpAffine(
        image,
        matrix,
        (new_w, new_h),
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )


def preprocess(image_path):
    """预处理入口：读取 → 纠偏 → V通道+OTSU二值化"""
    image = cv2.imread(image_path)
    if image is None:
        logger.error(f"无法读取图像: {image_path}")
        return None

    image = deskew(image)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    _, _, v = cv2.split(hsv)
    _, binary = cv2.threshold(v, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return binary
