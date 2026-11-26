"""
【职责说明】
1. 负责与 P40 显卡上的 Qwen 大模型交互。
2. JSON 解析容错：大模型返回的 JSON 极易因 max_tokens 不足被截断，_parse_json 做了逐级容错。
"""

import re
import json
import logging
import threading
import requests
from django.conf import settings

logger = logging.getLogger(__name__)
_p40_request_lock = threading.Lock()


def _post_qwen(prompt, max_tokens=300):
    with _p40_request_lock:
        headers = {}
        api_key = settings.ARCHIVE_AI.get("API_KEY", "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        res = requests.post(
            settings.ARCHIVE_AI["BASE_URL"],
            json={
                "model": settings.ARCHIVE_AI["MODEL_NAME"],
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.0,
                "max_tokens": max_tokens,
                "reasoning_budget_tokens": settings.ARCHIVE_AI.get(
                    "REASONING_BUDGET_TOKENS", 64
                ),
            },
            headers=headers,
            timeout=settings.ARCHIVE_AI.get("TIMEOUT", 30),
        )
        res.raise_for_status()
        return res.json()["choices"][0]["message"]["content"]


def _parse_json(content):
    if not content:
        raise ValueError("大模型返回为空")
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    start = content.find("{")
    if start == -1:
        raise ValueError("非 JSON")
    body = content[start:]
    for end in range(len(body), 0, -1):
        snippet = body[:end]
        for suffix in ("", "}", '"}', '"]}', '"]}}', "}}"):
            try:
                return json.loads(snippet + suffix)
            except json.JSONDecodeError:
                continue
    result = {}
    for key in ("rsid", "name", "csny", "worktime", "idcard", "reason"):
        m = re.search(rf'"{key}"\s*:\s*("([^"]*)"|null|([^,}}]+))', body)
        if m:
            raw = m.group(1).strip()
            if raw == "null":
                result[key] = None
            elif raw.startswith('"'):
                result[key] = raw.strip('"')
            else:
                result[key] = raw
    if result:
        return result
    raise ValueError("非 JSON")


def _clean_field(v):
    if v is None:
        return None
    v = str(v).strip()
    if not v or v.lower() == "null":
        return None
    return v


def _build_clue_str(ocr_info):
    clues = []
    if ocr_info.get("name"):
        clues.append(f"姓名={ocr_info['name']}")
    if ocr_info.get("csny"):
        clues.append(f"出生年月={ocr_info['csny']}")
    if ocr_info.get("worktime"):
        clues.append(f"参工时间={ocr_info['worktime']}")
    if ocr_info.get("idcard"):
        clues.append(f"身份证={ocr_info['idcard']}")
    return ", ".join(clues) if clues else "无"


def ask_qwen_to_match(ocr_text, ocr_info, available_persons):
    candidate_str = "\n".join(
        f"ID:{p['RSID']}, 姓名:{p['name']}, 出生:{p.get('CSNY', '')}, 参工:{p.get('WORKTIME', '')}"
        for p in available_persons
    )
    clue_str = _build_clue_str(ocr_info)
    prompt = f"""你是一个档案核对专家。你的任务是从候选人中判断该档案真正属于谁。
【重要】OCR 文本是一张表单，表单上可能出现多个人名，"领导签字/审批人"等不是本人。
【OCR 原文】
{ocr_text}
【正则初步提取（仅供参考）】
{clue_str}
【候选人列表】
{candidate_str}
【输出】严格按 JSON：
{{"rsid": "匹配到的ID或null", "reason": "一句话简述"}}"""
    try:
        content = _post_qwen(prompt, max_tokens=150)
        result_json = _parse_json(content)
        rsid = result_json.get("rsid")
        reason = result_json.get("reason", "")
        if rsid and rsid != "null":
            matched_person = next(
                (p for p in available_persons if str(p["RSID"]) == str(rsid)), None
            )
            if matched_person:
                return {
                    "status": "matched",
                    "person": matched_person,
                    "candidates": [],
                    "match_by": "AI挑人",
                    "qwen_reason": reason,
                    "source": "llm",
                }
        return {
            "status": "conflict",
            "person": None,
            "candidates": available_persons,
            "match_by": "AI无法确认",
            "qwen_reason": reason or "未能匹配",
            "source": "llm",
        }
    except Exception as e:
        logger.error(f"请求 P40 失败: {e}")
        raise


def ask_qwen_to_correct(ocr_text, ocr_info):
    clues = []
    if ocr_info.get("csny"):
        clues.append(f"出生年月={ocr_info['csny']}")
    if ocr_info.get("worktime"):
        clues.append(f"参工时间={ocr_info['worktime']}")
    if ocr_info.get("idcard"):
        clues.append(f"身份证={ocr_info['idcard']}")
    clue_str = ", ".join(clues) if clues else "无"
    prompt = f"""你是一个档案核对专家。下面的 OCR 原文可能因识别错误导致姓名/日期不准。
【重要】表单上可能有多个人名，请提取"档案本人"的字段，排除领导签字。
【OCR 原文】
{ocr_text}
【正则初步提取（仅供参考）】
{clue_str}
【输出】严格按 JSON：
{{"name": "...", "csny": "...", "worktime": "...", "idcard": "...", "reason": "简述"}}"""
    try:
        content = _post_qwen(prompt, max_tokens=150)
        result_json = _parse_json(content)
        return {
            "name": _clean_field(result_json.get("name")),
            "csny": _clean_field(result_json.get("csny")),
            "worktime": _clean_field(result_json.get("worktime")),
            "idcard": _clean_field(result_json.get("idcard")),
            "reason": result_json.get("reason", ""),
        }
    except Exception as e:
        logger.error(f"请求 P40 纠错失败: {e}")
        raise
