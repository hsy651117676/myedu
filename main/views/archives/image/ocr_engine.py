# myedu/main/views/archives/image/ocr_engine.py
"""
OCR 引擎：EasyOCR (P4 GPU) → RapidOCR (CPU) 降级

【业务语义 · 必须先读，再判断代码】
- 单卡 P4 跑 EasyOCR，CPU 跑 RapidOCR 兜底。
- max_workers=2 时，EasyOCR 走 _gpu_lock，RapidOCR 不加锁（实际跑过没崩）。
- 不要建议给 RapidOCR 加锁或改并发策略。
- 空闲 600 秒卸载 GPU 释放显存，是设计，不要改超时时间。
"""

import os
import time
import logging
import threading
import gc
import torch

os.environ["OMP_NUM_THREADS"] = "4"
os.environ["MKL_NUM_THREADS"] = "4"

logger = logging.getLogger(__name__)

_easy_reader = None
_rapid_reader = None
_engine_initialized = False
_engine_init_failed = False

# --- 并发与生命周期控制 ---
_active_users = 0
_last_active_time = time.time()
_idle_timeout = 600
_watcher_started = False

_state_lock = threading.Lock()
_gpu_lock = threading.Lock()


def init_engines():
    """初始化引擎，带有双重检查锁 + 失败标记"""
    global _easy_reader, _rapid_reader, _engine_initialized, _engine_init_failed

    if (_engine_initialized and _easy_reader is not None) or _engine_init_failed:
        return

    with _state_lock:
        if _easy_reader is not None or _engine_init_failed:
            return

        _engine_initialized = True
        try:
            import easyocr

            _easy_reader = easyocr.Reader(["ch_sim", "en"], gpu=True, verbose=False)
            logger.info("✅ 主力 OCR 引擎已就绪：EasyOCR (P4 GPU)")
        except Exception:
            logger.exception("🚨 EasyOCR GPU 初始化失败")

        try:
            from rapidocr_onnxruntime import RapidOCR

            _rapid_reader = RapidOCR()
            logger.info("✅ 备用 OCR 引擎已就绪：RapidOCR (CPU 限流 4 核)")
        except Exception:
            logger.exception("🚨 RapidOCR CPU 初始化失败")

        if _easy_reader is None and _rapid_reader is None:
            _engine_init_failed = True
            logger.critical("🚨 所有 OCR 引擎初始化失败，后续 recognize 将抛错")


def get_active_engine_name():
    """供外部查询当前主力引擎是谁"""
    init_engines()
    if _easy_reader is not None:
        return "easyocr_gpu"
    elif _rapid_reader is not None:
        return "rapidocr_cpu"
    return "none"


def _idle_watcher():
    """后台守护线程：空闲超时卸载 GPU 引擎释放显存"""
    global _easy_reader, _last_active_time
    while True:
        time.sleep(10)

        with _state_lock:
            if _easy_reader is None or _active_users > 0:
                continue

            idle_time = time.time() - _last_active_time
            if idle_time > _idle_timeout:
                logger.info(
                    f"💤 OCR 引擎已空闲 {idle_time:.0f} 秒，正在主动释放 P4 显存..."
                )
                _easy_reader = None
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                    torch.cuda.ipc_collect()
                gc.collect()
                logger.info("✅ P4 显存已清理完毕，引擎进入休眠状态。")


def recognize(processed_image):
    """核心识别入口：多客户端并发安全 + 空闲守护线程安全。
    两个引擎都不可用时抛出 RuntimeError，由调用方处理，
    避免静默返回空文本被伪装成"未匹配"。
    """
    global _easy_reader, _last_active_time, _watcher_started, _active_users

    if not _watcher_started:
        with _state_lock:
            if not _watcher_started:
                threading.Thread(target=_idle_watcher, daemon=True).start()
                _watcher_started = True
                logger.info(f"⏱️ 已启动显存守护线程，空闲超时时间：{_idle_timeout} 秒")

    with _state_lock:
        _active_users += 1
        init_engines()

    try:
        if _easy_reader is None and _rapid_reader is None:
            raise RuntimeError("OCR 引擎不可用：EasyOCR 与 RapidOCR 均初始化失败")

        full_text = ""

        if _easy_reader is not None:
            with _gpu_lock:
                try:
                    result = _easy_reader.readtext(
                        processed_image,
                        batch_size=1,
                        paragraph=False,
                        text_threshold=0.6,
                        mag_ratio=1.5,
                    )
                    full_text = " ".join([item[1] for item in result])
                except Exception:
                    logger.exception("⚠️ EasyOCR 运行报错")

        if not full_text and _rapid_reader is not None:
            try:
                result, _ = _rapid_reader(processed_image)
                if result:
                    full_text = " ".join([line[1] for line in result])
            except Exception:
                logger.exception("🚨 RapidOCR 兜底也失败了")

        return full_text

    finally:
        with _state_lock:
            _active_users -= 1
            _last_active_time = time.time()
