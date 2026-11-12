# myedu/main/views/archives/image/ocr_llm_helper.py
"""
Qwen3.8-flash 大模型调用：AI 挑人 + AI 纠错 + AI 从原文提取姓名

【业务语义 · 必须先读，再判断代码】
- P40 单卡跑 Qwen，_p40_request_lock 全局串行是设计（单卡只能串行），
  不要建议改成并发或加大锁粒度。
- AI 是匹配接力的分级兜底，判断不出返回 conflict 交人工，不是"万能兜底"。
- prompt 里明确排除"领导签字/审批人/经办人/表头词"是设计，不要简化。
- 性能瓶颈在 OCR（3~4 秒/张），AI（1~3 秒/次）只在正则失败后触发，
  正则已覆盖 90~94%，不要为了省 AI 调用而牺牲准确率。

★ 本版：
  1) ask_qwen_to_match       —— 带候选，AI 挑人（用于精确/模糊多选、近似候选、全库）
  2) ask_qwen_to_extract_name —— 不带候选，从 OCR 原文提取真实姓名（用于 extract_info 提取错）
  3) ask_qwen_to_correct     —— 带可选候选，纠正字段（保留兼容）
"""

import re
import json
import logging
import threading
import requests

logger = logging.getLogger(__name__)

QWEN_API_URL = "http://127.0.0.1:8080/v1/chat/completions"
QWEN_MODEL_NAME = "qwen3.8-flash-next-iq3_s"
QWEN_TIMEOUT = 30

_p40_request_lock = threading.Lock()


def _post_qwen(prompt, max_tokens=300):
    with _p40_request_lock:
        res = requests.post(
            QWEN_API_URL,
            json={
                "model": QWEN_MODEL_NAME,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.0,
                "max_tokens": max_tokens,
                "reasoning_budget_tokens": 64,
            },
            timeout=QWEN_TIMEOUT,
        )
        res.raise_for_status()
        return res.json()["choices"][0]["message"]["content"]


def _parse_json(content):
    """
    解析大模型返回的 JSON。
    容错：max_tokens 不足时返回会被截断，先严格匹配，失败后逐步截断尾部补齐，
    最后正则兜底提取字段。
    """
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
        logger.error(f"大模型返回格式非 JSON，原始返回: {content}")
        raise ValueError("大模型返回格式非 JSON")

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
        logger.warning(
            f"大模型返回被截断，已容错解析出 {list(result.keys())}: {content[:200]}"
        )
        return result

    logger.error(f"大模型返回格式非 JSON，原始返回: {content}")
    raise ValueError("大模型返回格式非 JSON")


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


# ==================== AI 挑人（带候选） ====================


def ask_qwen_to_match(ocr_text, ocr_info, candidates, scene=""):
    """
    带候选，AI 从候选中挑人。
    用于：精确/模糊多选、近似候选、本单位全库。
    candidates 必须有 RSID / name / CSNY / WORKTIME。
    """
    if not candidates:
        return {
            "status": "conflict",
            "person": None,
            "candidates": [],
            "match_by": "无候选",
            "qwen_reason": "候选列表为空",
            "source": "llm",
        }

    cand_lines = "\n".join(
        f"ID:{p['RSID']}, 姓名:{p['name']}, 出生:{p.get('CSNY', '')}, 参工:{p.get('WORKTIME', '')}"
        for p in candidates
    )
    clue_str = _build_clue_str(ocr_info)

    prompt = f"""你是一个档案核对专家。下面是 OCR 识别的一张表单原文，以及一份候选人名单。
你要判断这张表单真正属于谁。

【重要】表单上可能有多个人名：
- "姓名"栏：档案本人
- "领导签字""审批人""经办人""审核人""单位负责人"等栏：不是档案本人
- 表头/标题里的词（如"贵州省事业单位""教师资格"）：不是人名
OCR 识别可能有形近字错误（如 王→壬、师→蛳、白→自）。

【OCR 原文】
{ocr_text}

【OCR 初步提取（可能含错字，也可能提取错了非人名）】
{clue_str}

【候选人名单】
{cand_lines}

【判断规则】
1. 先定位原文"姓名"栏的人名，排除签字栏、审批人、表头标题词。
2. 若 OCR 姓名与某候选人姓名是形近字，用出生年月、参工时间交叉验证是否为同一人。
3. 若多个候选人都像，用出生年月、参工时间进一步区分。
4. 若无法确定唯一候选人，rsid 返回 null，不要猜。

【输出】严格按 JSON：
{{"rsid": "匹配到的候选人ID或null", "reason": "20字以内"}}"""

    try:
        content = _post_qwen(prompt, max_tokens=300)
        result_json = _parse_json(content)
        rsid = result_json.get("rsid")
        reason = result_json.get("reason", "")

        if rsid and rsid != "null":
            matched_person = next(
                (p for p in candidates if str(p["RSID"]) == str(rsid)), None
            )
            if matched_person:
                return {
                    "status": "matched",
                    "person": matched_person,
                    "candidates": [],
                    "match_by": scene or "AI纠错",
                    "qwen_reason": reason,
                    "source": "llm",
                }

        return {
            "status": "conflict",
            "person": None,
            "candidates": candidates,
            "match_by": "AI无法确认",
            "qwen_reason": reason or "未能匹配到唯一人员",
            "source": "llm",
        }
    except Exception as e:
        logger.error(f"请求 P40 大模型失败: {e}")
        raise


# ==================== AI 从原文提取姓名（不带候选） ====================


def ask_qwen_to_extract_name(ocr_text):
    """
    不带候选，只从 OCR 原文提取"姓名"栏的真实姓名。
    用于 extract_info 提取错（把表头词当人名）时的补救。
    返回 (name, reason)，name 可能为 None。
    """
    prompt = f"""你是一个档案核对专家。下面是 OCR 识别的一张表单原文。
OCR 可能识别错误，也可能把表头词（如"贵州省事业单位""教师资格"）误当成姓名。

【重要】表单上可能有多个人名：
- "姓名"栏：档案本人
- "领导签字""审批人""经办人""审核人""单位负责人"等栏：不是档案本人
- 表头、标题里的词（如"贵州省""事业单位""教师资格"）：不是人名

【OCR 原文】
{ocr_text}

【任务】
1. 找到表单上"姓名"栏对应的人名（2~4 个汉字）。
2. 排除签字栏、审批人、经办人、审核人。
3. 排除表头、标题词。
4. 如果原文里确实没有人名（只有表头、签字），返回 null。

【输出】严格按 JSON：
{{"name": "真实姓名或null", "reason": "20字以内"}}"""

    try:
        content = _post_qwen(prompt, max_tokens=100)
        result = _parse_json(content)
        return _clean_field(result.get("name")), result.get("reason", "") or ""
    except Exception as e:
        logger.error(f"请求 P40 大模型提取姓名失败: {e}")
        raise


# ==================== AI 纠错（带可选候选，保留兼容） ====================


def ask_qwen_to_correct(ocr_text, ocr_info, candidates=None):
    clues = []
    if ocr_info.get("csny"):
        clues.append(f"出生年月={ocr_info['csny']}")
    if ocr_info.get("worktime"):
        clues.append(f"参工时间={ocr_info['worktime']}")
    if ocr_info.get("idcard"):
        clues.append(f"身份证={ocr_info['idcard']}")
    clue_str = ", ".join(clues) if clues else "无"

    cand_str = ""
    if candidates:
        lines = [
            f"ID:{p['RSID']}, 姓名:{p['name']}, 出生:{p.get('CSNY', '')}, 参工:{p.get('WORKTIME', '')}"
            for p in candidates
        ]
        cand_str = "\n【近似候选人名单】\n" + "\n".join(lines) + "\n"

    prompt = f"""你是一个档案核对专家。下面的 OCR 原文可能因识别错误导致姓名/日期不准。

【重要】表单上可能有多个人名：
- "姓名"栏：档案本人
- "领导签字""审批人""经办人""审核人"等栏：不是档案本人
- 表头/标题里的词（如"贵州省事业单位""教师资格"）：不是人名
请提取"档案本人"的字段。

【OCR 原文】
{ocr_text}

【正则初步提取（可能含 OCR 错字，仅供参考）】
{clue_str}
{cand_str}
【任务】
1. 提取"档案本人"的姓名、出生年月、参工时间、身份证。
2. 若给了【近似候选人名单】，且 OCR 姓名与某候选人是形近字，
   结合出生年月、参工时间判断是否为同一人，若是，返回候选人姓名和 ID。
3. 提取不到返回 null，不要编造。

【输出】严格按 JSON：
{{"name": "...", "csny": "...", "worktime": "...", "idcard": "...", "rsid": "匹配到的候选人ID或null", "reason": "20字以内"}}"""

    try:
        content = _post_qwen(prompt, max_tokens=300)
        result_json = _parse_json(content)
        return {
            "name": _clean_field(result_json.get("name")),
            "csny": _clean_field(result_json.get("csny")),
            "worktime": _clean_field(result_json.get("worktime")),
            "idcard": _clean_field(result_json.get("idcard")),
            "rsid": result_json.get("rsid"),
            "reason": result_json.get("reason", ""),
        }
    except Exception as e:
        logger.error(f"请求 P40 大模型纠错失败: {e}")
        raise
