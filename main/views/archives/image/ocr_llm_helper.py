# ocr_llm_helper.py
import re
import json
import logging
import requests
import threading

logger = logging.getLogger(__name__)

QWEN_API_URL = "http://127.0.0.1:8080/v1/chat/completions"
QWEN_MODEL_NAME = "qwen3.8-flash-next-iq3_s"
QWEN_TIMEOUT = 30

# 【核心锁】：多客户端并发时，强制排队请求 P40
_p40_request_lock = threading.Lock()


def _build_clue_str(ocr_info):
    """把有值的线索拼成字符串，避免 prompt 里一堆 None 干扰模型。"""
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


def _post_qwen(prompt, max_tokens=150):
    """统一 Qwen 请求封装，返回 content 字符串。"""
    with _p40_request_lock:
        res = requests.post(
            QWEN_API_URL,
            json={
                "model": QWEN_MODEL_NAME,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.0,
                "max_tokens": max_tokens,
            },
            timeout=QWEN_TIMEOUT,
        )
        res.raise_for_status()
        return res.json()["choices"][0]["message"]["content"]


def _parse_json(content):
    """从模型返回里抠出 JSON 对象。"""
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if not match:
        logger.error(f"大模型返回格式非 JSON，原始返回: {content}")
        raise ValueError("大模型返回格式非 JSON")
    return json.loads(match.group(0))


def _clean_field(v):
    """字段清洗：None / 空串 / 'null' 统一为 None。"""
    if v is None:
        return None
    v = str(v).strip()
    if not v or v.lower() == "null":
        return None
    return v


# ==================== AI 挑人（正则多选/重名时） ====================


def ask_qwen_to_match(ocr_text, ocr_info, available_persons):
    """请求 P40 Qwen 进行档案人员纠错与匹配。
    多字段交叉校验（姓名 + 出生年月 + 参工时间），
    并明确排除"领导签字/审批人/经办人"等干扰人名。
    """
    ocr_name = ocr_info.get("name", "")

    candidate_str = "\n".join(
        [
            f"ID:{p['RSID']}, 姓名:{p['name']}, 出生:{p.get('CSNY', '')}, 参工:{p.get('WORKTIME', '')}"
            for p in available_persons
        ]
    )

    clue_str = _build_clue_str(ocr_info)

    prompt = f"""你是一个档案核对专家。你的任务是从候选人中判断该档案真正属于谁。

【重要】OCR 文本是一张表单，表单上可能出现多个人名，例如：
- "姓名"栏：档案本人
- "领导签字""审批人""经办人""单位负责人""审核人"等栏：不是档案本人
- 正文中提到的其他人名：不是档案本人
你必须判断哪个名字是"档案本人"，不能把领导签字、审批人误判为本人。

【OCR 原文】
{ocr_text}

【正则初步提取的线索（可能含 OCR 错字）】
{clue_str}

【候选人列表】
{candidate_str}

【判断规则】
1. 优先定位"姓名"栏对应的人名，排除"领导签字/审批人/经办人/审核人"等栏的人名。
2. 用多个字段交叉校验，不能只看姓名：
   - 出生年月：OCR 的出生年月应与候选人的 CSNY 一致（至少年份一致）
   - 参工时间：OCR 的参工时间应与候选人的 WORKTIME 一致（至少年份一致）
3. 若 OCR 姓名有错字（形近字、同音字），结合出生年月、参工时间判断是否为同一人。
4. 若多个候选人姓名都匹配，用出生年月、参工时间进一步区分。
5. 若无法确定唯一候选人，返回 null，不要猜测。

【输出】严格按 JSON：
{{"rsid": "匹配到的ID或null", "reason": "一句话简述判断依据"}}
注意：reason 限制在 40 个字以内，不要废话。"""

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
                    "match_by": "AI纠错",
                    "qwen_reason": reason,
                    "source": "llm",
                }

        return {
            "status": "conflict",
            "person": None,
            "candidates": available_persons,
            "match_by": "大模型无法确认",
            "qwen_reason": reason or "未能匹配到唯一人员",
            "source": "llm",
        }

    except Exception as e:
        logger.error(f"请求 P40 大模型失败: {e}")
        raise


# ==================== AI 纠错（not_found 时，从原文纠正字段） ====================


def ask_qwen_to_correct(ocr_text, ocr_info):
    """not_found 场景：让 AI 从 OCR 原文纠正字段（姓名/出生年月/参工时间/身份证）。
    不从候选人里挑，只返回 AI 判断的字段值，供上层重新精确匹配。
    同样排除"领导签字/审批人/经办人"干扰。
    """
    clues = []
    if ocr_info.get("csny"):
        clues.append(f"出生年月={ocr_info['csny']}")
    if ocr_info.get("worktime"):
        clues.append(f"参工时间={ocr_info['worktime']}")
    if ocr_info.get("idcard"):
        clues.append(f"身份证={ocr_info['idcard']}")
    clue_str = ", ".join(clues) if clues else "无"

    prompt = f"""你是一个档案核对专家。下面的 OCR 原文可能因识别错误导致姓名/日期不准。

【重要】表单上可能有多个人名：
- "姓名"栏：档案本人
- "领导签字""审批人""经办人""审核人"等栏：不是档案本人
请提取"档案本人"的字段，不要把领导签字/审批人的名字当作档案本人。

【OCR 原文】
{ocr_text}

【正则初步提取（可能含 OCR 错字，仅供参考）】
{clue_str}

【任务】
结合原文上下文，纠正/提取"档案本人"的真实字段：
- 姓名：2-4 个汉字
- 出生年月：YYYYMM（如 200012）
- 参工时间：YYYYMM（如 202308）
- 身份证：18 位（原文有才提，没有则 null）

提取不到返回 null，不要编造。

【输出】严格按 JSON：
{{"name": "...", "csny": "...", "worktime": "...", "idcard": "...", "reason": "一句话简述"}}
注意：reason 限制在 40 个字以内，不要解释过程，不要废话。"""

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
        logger.error(f"请求 P40 大模型纠错失败: {e}")
        raise
