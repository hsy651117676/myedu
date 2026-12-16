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
【导入方式说明（本次修复唯一改动）】
easyocr(torch) 与 rapidocr_onnxruntime(onnxruntime) 原先在模块顶层导入，
导致 Django 启动阶段就拉起整套推理运行时；与 Werkzeug reloader /
gunicorn 线程交叉等待时会触发 futex 死锁（现象：端口仍在监听，
但 accept 队列堆满、连接上的 ClientHello 一个字节都不被读取）。
现改为在 _init_engines() 内部惰性导入，业务逻辑与调用方式完全不变。
同时把 OMP/MKL 线程数提到模块顶部：这两个变量必须在任何推理库
被导入之前生效，否则红线 4 的「8 核」实际不成立（默认会吃满所有核）。
"""

import os
import cv2
import logging
import threading
import numpy as np

# 【前置：线程数必须在导入 torch / onnxruntime 之前设定】
# 用 setdefault 与 settings.py 的 CUDA_VISIBLE_DEVICES 互不干扰。
os.environ.setdefault("OMP_NUM_THREADS", "8")
os.environ.setdefault("MKL_NUM_THREADS", "8")

logger = logging.getLogger(__name__)
_gpu_reader = None
_gpu_lock = threading.Lock()
_cpu_reader = None


def _init_engines():
    global _gpu_reader, _cpu_reader
    with _gpu_lock:
        if _gpu_reader is None:
            try:
                # 惰性导入：只有真正要跑 P4 时才加载 torch
                import easyocr

                _gpu_reader = easyocr.Reader(["ch_sim", "en"], gpu=True, verbose=False)
                logger.info("✅ P4 (EasyOCR) 引擎就绪")
            except Exception:
                logger.exception("🚨 P4 (EasyOCR) 初始化失败")
        if _cpu_reader is None:
            try:
                # 惰性导入：只有真正要跑 CPU 引擎时才加载 onnxruntime
                from rapidocr_onnxruntime import RapidOCR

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
    # 1) cv2 主路读灰度
    image = cv2.imread(image_path, cv2.IMREAD_GRAYSCALE)
    if image is None:
        # 兜底：12bit JPEG / 伪装后缀的 PNG·TIFF / 16bit 图，cv2 会返回 None
        try:
            from PIL import Image

            Image.MAX_IMAGE_PIXELS = None
            image = np.array(Image.open(image_path).convert("L"))
            logger.warning(f"cv2 解码失败，PIL 兜底成功: {image_path}")
        except Exception:
            logger.error(
                f"图像解码失败（cv2 + PIL 均失败）: {image_path}", exc_info=True
            )
    if image is None:
        return None

    # 2) 纠偏：水平投影方差最大化
    def _score(ink, center, a):
        m = cv2.getRotationMatrix2D(center, a, 1.0)
        r = cv2.warpAffine(
            ink, m, (ink.shape[1], ink.shape[0]), flags=cv2.INTER_NEAREST, borderValue=0
        )
        return float(np.var(np.diff(r.sum(axis=1))))

    s = 1200.0 / image.shape[0]
    small = cv2.resize(image, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    _, mask = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ink = (mask > 0).astype(np.float32)

    angle = 0.0
    if 0.001 < ink.mean() < 0.6:  # 空白页 / 大面积黑不估
        center = (ink.shape[1] / 2.0, ink.shape[0] / 2.0)
        base = _score(ink, center, 0.0)
        if base > 0:
            coarse = max(
                np.arange(-15.0, 15.0 + 1e-9, 1.0), key=lambda a: _score(ink, center, a)
            )
            best = max(
                np.arange(coarse - 1.0, coarse + 1.0 + 1e-9, 0.1),
                key=lambda a: _score(ink, center, a),
            )
            if _score(ink, center, best) / base >= 1.03:  # 提升不足 3% 就不转
                angle = float(best)

    if abs(angle) >= 0.5:
        m = cv2.getRotationMatrix2D(
            (image.shape[1] / 2.0, image.shape[0] / 2.0), angle, 1.0
        )
        image = cv2.warpAffine(
            image,
            m,
            (image.shape[1], image.shape[0]),
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=255,
        )

    # 3) 二值化：背景归一化 + OTSU
    bg = cv2.GaussianBlur(image, (0, 0), 25)
    norm = cv2.divide(image, bg, scale=255)
    _, binary = cv2.threshold(norm, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    # 3b) 可观测性：把"切错了"从隐形变可见（只有一行，不参与决策）
    fg = float((binary < 128).mean())
    if not (0.003 < fg < 0.25):
        logger.warning(
            f"前景比异常 {os.path.basename(image_path)} "
            f"fg={fg * 100:.1f}%，OTSU 可能切错"
        )

    # 4) 150DPI 缩图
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
