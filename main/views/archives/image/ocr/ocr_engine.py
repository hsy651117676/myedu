# myedu/main/views/archives/image/ocr/ocr_engine.py
"""
【职责说明】
1. 图像预处理：纠偏 + OTSU 二值化 + 150DPI 缩图。
2. P4 引擎：EasyOCR (GPU)。
3. CPU 引擎：RapidOCR (8核)。
======================================================================
【底层测试血泪史与性能红线（严禁修改）】
1. 【显卡绑定】物理机 0=P4，1=P40。CUDA底层 1=P4，由环境变量控制。
2. 【150 DPI 缩图】原图 600 DPI 耗时 3.2s；缩至 150 DPI 耗时 2.1s，提速 30% 且避开 200DPI 截断字的坑。
3. 【P4 并发红线】多线程会导致单图耗时暴涨（2.1s -> 3.1s），必须单线程。
4. 【CPU 并发红线】分配 8 核（2.4s），16 核会卡死 MySQL。
5. 【Batch Size 红线】EasyOCR 的 batch_size 必须为 1。
======================================================================
"""

import os
import cv2
import logging
import threading
import numpy as np
import easyocr
from rapidocr_onnxruntime import RapidOCR

logger = logging.getLogger(__name__)
_gpu_reader = None
_gpu_lock = threading.Lock()
_cpu_reader = None


def _init_engines():
    global _gpu_reader, _cpu_reader
    with _gpu_lock:
        if _gpu_reader is None:
            try:
                _gpu_reader = easyocr.Reader(["ch_sim", "en"], gpu=True, verbose=False)
                logger.info("✅ P4 (EasyOCR) 引擎就绪")
            except Exception:
                logger.exception("🚨 P4 (EasyOCR) 初始化失败")
        if _cpu_reader is None:
            try:
                os.environ["OMP_NUM_THREADS"] = "8"
                os.environ["MKL_NUM_THREADS"] = "8"
                try:
                    _cpu_reader = RapidOCR(
                        intra_op_num_threads=8, inter_op_num_threads=1
                    )
                except TypeError:
                    _cpu_reader = RapidOCR()
                logger.info("✅ CPU (RapidOCR 8核) 引擎就绪")
            except Exception:
                logger.exception("🚨 CPU (RapidOCR) 初始化失败")


def preprocess_and_resize(image_path):
    image = cv2.imread(image_path)
    if image is None:
        return None
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    coords = np.column_stack(np.where(gray > 0))
    if len(coords) > 100:
        rect = cv2.minAreaRect(coords.astype(np.float32))
        angle = rect[-1]
        if angle < -45:
            angle = 90 + angle
        if 0.5 < abs(angle) <= 30:
            center = (image.shape[1] // 2, image.shape[0] // 2)
            matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
            image = cv2.warpAffine(
                image,
                matrix,
                (image.shape[1], image.shape[0]),
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=(255, 255, 255),
            )
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    _, _, v = cv2.split(hsv)
    _, binary = cv2.threshold(v, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    h, w = binary.shape[:2]
    current_dpi = max(h, w) / (297 / 25.4)
    if current_dpi > 150:
        scale = 150 / current_dpi
        binary = cv2.resize(
            binary, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA
        )
    return binary


def recognize_p4(processed_image):
    _init_engines()
    if _gpu_reader is None:
        return ""
    try:
        result = _gpu_reader.readtext(
            processed_image,
            batch_size=1,
            paragraph=False,
            text_threshold=0.6,
            mag_ratio=1.0,
        )
        return " ".join([item[1] for item in result])
    except Exception:
        logger.exception("P4 识别异常")
        return ""


def recognize_cpu(processed_image):
    _init_engines()
    if _cpu_reader is None:
        return ""
    try:
        res, _ = _cpu_reader(processed_image)
        return " ".join([line[1] for line in res]) if res else ""
    except Exception:
        logger.exception("CPU 识别异常")
        return ""
