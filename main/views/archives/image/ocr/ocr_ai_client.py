"""
this:myedu/main/views/archives/image/ocr/ocr_ai_client.py
【职责说明】
1. 负责与 P40 显卡上的 Qwen 大模型交互。
2. JSON 解析容错：大模型返回的 JSON 极易因 max_tokens 不足被截断，_parse_json 做了逐级容错。
3. 增加置信度 (confidence) 解析与业务阈值判断（>=80% 自动过，否则转人工）。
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
    for key in ("rsid", "confidence", "name", "csny", "worktime", "idcard", "reason"):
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

    # ★ 修改 Prompt，强调综合判断，并限制 reason 字数
    prompt = f"""你是一个档案核对专家。你的任务是从候选人中判断该档案真正属于谁。
【重要】OCR 文本是一张表单，表单上可能出现多个人名，"领导签字/审批人"等不是本人。
【判断规则】
1. 你必须【综合判断】三个维度：姓名（包括同音字/形近字识别错误）、出生年月、参工时间。
2. 如果姓名匹配，但【出生年月】或【参工时间】与 OCR 原文严重冲突（比如年份差 5 年以上），说明虽然同名，但不是同一个人，置信度必须给极低（<30）。
3. 如果姓名包含错别字（如“李景”和“李京”），但出生年月和参工时间完全一致，说明极大概率是同一个人，置信度应给高（>80）。
4. 如果只有姓名对得上，没有任何时间线索辅助确认，置信度最高只能给 70，必须交由人工确认。

【OCR 原文】
{ocr_text}
【正则初步提取（仅供参考，可能有错）】
{clue_str}
【候选人列表】
{candidate_str}

【输出要求】严格按 JSON 输出，不要任何多余解释：
{{"rsid": "匹配到的ID或null", "confidence": 0到100的整数, "reason": "限20字以内简述理由"}}"""

    try:
        # ★ max_tokens 稍微调大到 200，保证 20 字以内的 JSON 绝对不被截断
        content = _post_qwen(prompt, max_tokens=200)
        result_json = _parse_json(content)
        rsid = result_json.get("rsid")

        raw_conf = result_json.get("confidence", 0)
        try:
            if isinstance(raw_conf, str):
                confidence = int(re.sub(r"\D", "", raw_conf))
            else:
                confidence = int(raw_conf)
        except (ValueError, TypeError):
            confidence = 0

        # ★ 限制在 0-100 之间
        confidence = max(0, min(100, confidence))

        reason = result_json.get("reason", "")
        reason_with_conf = f"置信度:{confidence}%. {reason}"

        if rsid and str(rsid).lower() != "null":
            matched_person = next(
                (p for p in available_persons if str(p["RSID"]) == str(rsid)), None
            )
            if matched_person:
                # 幻觉拦截
                ocr_name = ocr_info.get("name")
                p_name = matched_person.get("name")
                if ocr_name and p_name:
                    if ocr_name not in p_name and p_name not in ocr_name:
                        logger.warning(
                            f"[AI幻觉拦截] OCR名={ocr_name}, AI选了={p_name}"
                        )
                        return {
                            "status": "conflict",
                            "person": None,
                            "candidates": available_persons,
                            "match_by": "AI选出的人与OCR名字冲突",
                            "qwen_reason": f"冲突拦截. {reason_with_conf}",
                            "source": "llm_intercepted",
                        }

                # 阈值判断
                if confidence >= 80:
                    return {
                        "status": "matched",
                        "person": matched_person,
                        "candidates": [],
                        "match_by": f"AI综合确认(置信度{confidence}%)",
                        "qwen_reason": reason_with_conf,
                        "source": "llm",
                    }
                else:
                    return {
                        "status": "conflict",
                        "person": None,
                        "candidates": available_persons,
                        "match_by": f"AI置信度不足({confidence}%)",
                        "qwen_reason": reason_with_conf,
                        "source": "llm",
                    }

        return {
            "status": "conflict",
            "person": None,
            "candidates": available_persons,
            "match_by": f"AI无法确认(置信度{confidence}%)",
            "qwen_reason": reason_with_conf,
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
{{"name": "...", "csny": "...", "worktime": "...", "idcard": "...", "reason": "限15字以内简述"}}"""
    try:
        # ★ 同理，max_tokens 给到 200
        content = _post_qwen(prompt, max_tokens=200)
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
