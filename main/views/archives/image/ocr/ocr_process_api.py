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


def _parse_pdf_name(fn):
    """按 PDF 命名规则解析出姓名/出生年月/材料名称/材料形成时间。

    合规写法（与页面操作说明一致）：
      普通：姓名_材料名称_YYYYMMDD.pdf
      同名：姓名_YYYYMM_材料名称_YYYYMMDD.pdf
    不合规返回 None，由调用方跳过（不处理，也不报错）。
    """
    stem = fn[:-4] if fn.lower().endswith(".pdf") else fn
    parts = [p.strip() for p in stem.split("_") if p.strip()]
    if len(parts) < 3:
        return None
    form_time = parts[-1]
    if not (len(form_time) == 8 and form_time.isdigit()):
        return None
    name = parts[0]
    if len(parts) >= 4 and len(parts[1]) == 6 and parts[1].isdigit():
        csny = parts[1]
        material = "_".join(parts[2:-1])
    else:
        csny = None
        material = "_".join(parts[1:-1])
    if not material:
        return None
    return {
        "name": name,
        "csny": csny,
        "material": material,
        "form_time": form_time,
        "files": [fn],
    }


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
    mode = (request.GET.get("mode") or "flat").strip().lower()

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
        if mode == "pdf":
            # PDF 模式：文件名即姓名，一份 PDF 算一份材料，不做 OCR，直接按文件名匹配
            pdfs = sorted(f for f in os.listdir(scan_dir) if f.lower().endswith(".pdf"))
            groups = [g for g in (_parse_pdf_name(f) for f in pdfs) if g]
            skipped = len(pdfs) - len(groups)
            if skipped:
                logger.warning(
                    f"PDF 文件名不合规已跳过 {skipped} 份 "
                    f"（需 姓名_材料名称_YYYYMMDD.pdf 或 姓名_YYYYMM_材料名称_YYYYMMDD.pdf）"
                )
        else:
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
                if isinstance(group, dict):
                    # PDF 模式：姓名/材料/形成时间都在文件名里，不需要 OCR
                    ocr_queue.put((idx, group, full_text))
                    return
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
                    _files = group["files"] if isinstance(group, dict) else group
                    data = {
                        "index": idx + 1,
                        "files": _files,
                        "first_file": _files[0],
                        "last_file": _files[-1],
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
