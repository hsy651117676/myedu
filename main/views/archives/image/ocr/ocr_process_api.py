# myedu/main/views/archives/image/ocr/ocr_process_api.py
"""
【职责说明】
API 入口：处理 OCR 批量扫描流水线。
采用“生产者-消费者”并发模型，完全不碰业务拼装。
"""

import os
import re
import json
import queue
import logging
from concurrent.futures import ThreadPoolExecutor
from django.http import StreamingHttpResponse, JsonResponse
from django.contrib.auth.decorators import login_required
from .ocr_engine import preprocess_and_resize, recognize_p4, recognize_cpu
from .ocr_writer import (
    get_cached_ocr_text,
    set_cached_ocr_text,
    get_cached_unit_persons,
    get_all_persons_list,
)
from .ocr_service import process_one
from .ocr_regex_matcher import extract_info

# ★ 增加 IP 获取
from main.middleware import _client_ip

logger = logging.getLogger(__name__)
AUTO_SCAN_DIR = "/mnt/work/AutoScan"


def _get_channel_dir(channel):
    channel = str(channel or "").strip()
    if not re.match(r"^\d{2}$", channel):
        channel = "01"
    return f"{AUTO_SCAN_DIR}_{channel}"


def _safe_int(value, default=0):
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


@login_required
def ocr_verify_api(request):
    unit_id = _safe_int(request.GET.get("unit_id"), 0)
    channel = request.GET.get("channel", "01")
    pages_per_person = max(1, _safe_int(request.GET.get("pages"), 1))

    # ★ 提取当前操作者信息
    client_ip = _client_ip(request)
    username = getattr(request.user, "username", "?")

    scan_dir = _get_channel_dir(channel)
    if not os.path.exists(scan_dir):
        return JsonResponse({"code": 400, "msg": f"通道目录不存在: {scan_dir}"})

    unit_persons = get_cached_unit_persons(unit_id)
    all_persons = get_all_persons_list()

    def _sse(obj):
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

    def generate():
        # ★ 1. 入口日志
        logger.info(
            f"OCR流水线启动 user={username} ip={client_ip} unit_id={unit_id} channel={channel}"
        )

        yield _sse({"type": "initializing"})
        files = sorted(
            f
            for f in os.listdir(scan_dir)
            if f.lower().endswith((".jpg", ".jpeg", ".png"))
        )
        groups = [
            files[i : i + pages_per_person]
            for i in range(0, len(files), pages_per_person)
            if len(files[i : i + pages_per_person]) == pages_per_person
        ]
        total = len(groups)
        matched_rsids = set()
        yield _sse({"type": "total", "total": total})
        done_count = 0
        ocr_queue = queue.Queue()
        for i in range(total):
            yield _sse({"type": "start_one", "idx": i})

        def _ocr_producer(idx, group, use_cpu):
            full_text = ""
            try:
                filepath = os.path.join(scan_dir, group[0])
                cached_text, ck = get_cached_ocr_text(filepath)
                if cached_text:
                    full_text = cached_text
                else:
                    processed = preprocess_and_resize(filepath)
                    if processed is not None:
                        if use_cpu:
                            full_text = recognize_cpu(processed)
                        else:
                            full_text = recognize_p4(processed)
                    set_cached_ocr_text(ck, full_text)
            except Exception as e:
                logger.error(f"OCR 生产失败 idx={idx}: {e}")
            ocr_queue.put((idx, group, full_text))

        half = total // 2
        gpu_groups, cpu_groups = groups[:half], groups[half:]
        with (
            ThreadPoolExecutor(max_workers=1) as gpu_pool,
            ThreadPoolExecutor(max_workers=1) as cpu_pool,
        ):
            for i, g in enumerate(gpu_groups):
                gpu_pool.submit(_ocr_producer, i, g, False)
            for i, g in enumerate(cpu_groups):
                cpu_pool.submit(_ocr_producer, half + i, g, True)
            for _ in range(total):
                idx, group, full_text = ocr_queue.get()
                try:
                    _, data = process_one(
                        idx,
                        group,
                        scan_dir,
                        unit_persons,
                        all_persons,
                        matched_rsids,
                        full_text_override=full_text,
                    )
                    matched_p = data.get("matched_person")
                    if matched_p:
                        matched_rsids.add(matched_p.get("RSID"))
                except Exception as e:
                    logger.error(f"匹配过程异常 idx={idx}: {e}")
                    data = {
                        "index": idx + 1,
                        "files": group,
                        "first_file": group[0],
                        "last_file": group[-1],
                        "ocr_text": full_text[:500],
                        "ocr_name": "",
                        "ocr_csny": "",
                        "ocr_worktime": "",
                        "ocr_idcard": "",
                        "match_status": "not_found",
                        "matched_person": None,
                        "candidates": [],
                        "match_by": "系统异常",
                        "source": "system",
                        "qwen_reason": "",
                    }
                done_count += 1
                yield _sse(
                    {"type": "result", "item": data, "done": done_count, "total": total}
                )
        yield _sse(
            {
                "type": "all_done",
                "unmatched_persons": [
                    p for p in unit_persons if p.get("RSID") not in matched_rsids
                ],
            }
        )

        # ★ 2. 完成日志
        logger.info(f"OCR流水线完成 user={username} ip={client_ip} total={total}")

    response = StreamingHttpResponse(generate(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response
