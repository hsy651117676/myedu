# myedu/main/views/archives/image/ocr/ocr_service.py
"""
【职责说明】
1. 核心业务调度：调用 match_person 匹配。
2. 结果数据结构封装：将 OCR 识别信息与匹配结果组合成前端需要的标准字典（包含 unit 等）。
3. PDF 模式特殊处理。
"""

import os
import logging
from .ocr_regex_matcher import match_person, extract_info

logger = logging.getLogger(__name__)


def _match_unit_only_by_name(ocr_info, unit_persons, matched_rsids):
    name, csny = ocr_info.get("name"), ocr_info.get("csny")
    if not name:
        return {
            "status": "not_found",
            "person": None,
            "candidates": [],
            "match_by": "姓名为空",
            "source": "system",
        }
    available = [p for p in unit_persons if p["RSID"] not in matched_rsids]
    exact = [p for p in available if p["name"] == name]
    if not exact:
        return {
            "status": "not_found",
            "person": None,
            "candidates": [],
            "match_by": "本单位无此人",
            "source": "system",
        }
    if len(exact) == 1:
        return {
            "status": "matched",
            "person": exact[0],
            "candidates": [],
            "match_by": "本单位姓名精确",
            "source": "rule",
        }
    if csny:
        filtered = [
            p for p in exact if p.get("CSNY") and str(p["CSNY"]).startswith(csny)
        ]
        if len(filtered) == 1:
            return {
                "status": "matched",
                "person": filtered[0],
                "candidates": [],
                "match_by": "本单位姓名+出生年月",
                "source": "rule",
            }
        exact = filtered
    return {
        "status": "not_found",
        "person": None,
        "candidates": [],
        "match_by": f"本单位同名{len(exact)}人,无法区分",
        "source": "system",
    }


def process_one(
    idx,
    group,
    scan_dir,
    unit_persons,
    all_persons,
    matched_rsids,
    full_text_override=None,
):
    if isinstance(group, dict) and group.get("material") is not None:
        ocr_info = {
            "name": group["name"],
            "csny": group["csny"],
            "worktime": None,
            "idcard": None,
        }
        full_text = ""
        result_files = group["files"]
        match_result = _match_unit_only_by_name(ocr_info, unit_persons, matched_rsids)
        pdf_meta = {"material": group["material"], "form_time": group["form_time"]}
    else:
        files = group
        if full_text_override is not None:
            full_text = full_text_override
            ocr_info = extract_info(full_text)
        else:
            from .ocr_engine import preprocess_and_resize, recognize_p4

            filepath = os.path.join(scan_dir, files[0])
            processed = preprocess_and_resize(filepath)
            full_text = recognize_p4(processed) if processed is not None else ""
            ocr_info = extract_info(full_text)
        match_result = match_person(
            ocr_info, unit_persons, all_persons, matched_rsids, full_text
        )
        result_files = group
        pdf_meta = None
    matched_p = match_result["person"]
    if matched_p:
        matched_p = {
            "RSID": matched_p.get("RSID"),
            "name": matched_p.get("name") or matched_p.get("XM") or "",
            "CSNY": matched_p.get("CSNY") or "",
            "WORKTIME": matched_p.get("WORKTIME") or "",
            "unit": matched_p.get("unit") or "",  # 强制保证 unit 字段不丢失
        }
    item = {
        "index": idx + 1,
        "files": result_files,
        "first_file": result_files[0],
        "last_file": result_files[-1],
        "ocr_text": full_text[:500],
        "ocr_name": ocr_info.get("name") or "",
        "ocr_csny": ocr_info.get("csny") or "",
        "ocr_worktime": ocr_info.get("worktime") or "",
        "ocr_idcard": ocr_info.get("idcard") or "",
        "match_status": match_result["status"],
        "matched_person": matched_p,
        "candidates": match_result["candidates"],
        "match_by": match_result["match_by"],
        "source": match_result.get("source", "rule"),
        "qwen_reason": match_result.get("qwen_reason", ""),
    }
    if pdf_meta:
        item["pdf_meta"] = pdf_meta
    return idx, item
