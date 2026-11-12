# myedu/main/views/archives/image/ocr_match.py
"""
OCR 人员匹配漏斗：本单位 → 全局 → AI 分级兜底

【业务语义 · 必须先读，再判断代码】
- 内部档案管理系统，登录用户都是档案操作员，权限相同，不存在多租户越权。
- 匹配不是"规则为主、AI 兜底"，而是分级接力，由宽到窄、逐步收紧：
  第一级 本单位精确/模糊（正则）
  第二级 全局精确/模糊（正则）
  第三级 AI 看原文纠错（不带候选）—— 解决 extract_info 提取错（把表头词当人名）
  第四级 AI + 近似候选（种子 = 第三级提取的姓名）—— 解决形近字残留
  第五级 AI + 本单位全库（≤600 人）—— AI 最后的语义兜底
  最后 人工
- 证据强度：
  * 本单位精确唯一 → 强证据（范围小），可 matched/rule。
  * 全局精确唯一 → 弱证据（范围大，全库恰好一个同名不代表本人），必须 AI 确认。
  * 多字段交叉验证唯一（姓名+出生年+参工年）→ 强证据，可 matched/rule。
  * 本单位模糊唯一 → fuzzy（需人工），不是 matched。
  * 全局模糊非空（哪怕 1 人）→ 交 AI，不判唯一。
- 性能瓶颈在 OCR（3~4 秒/张），AI（1~3 秒/次）只在正则失败后触发，
  正则已覆盖 90~94%，不要为了省 AI 调用而牺牲准确率。
"""

import logging

from .ocr_llm_helper import (
    ask_qwen_to_match,
    ask_qwen_to_extract_name,
    ask_qwen_to_correct,
)

logger = logging.getLogger(__name__)


# ==================== 近似候选预筛 ====================


def _get_near_candidates(seed_name, persons, limit=30):
    """
    以 seed_name 为种子，取近似候选：字符交集 + 长度差 ≤ 1，按交集数排序。
    不需要形近字表——形近字判断交给 AI。
    本单位 ≤600 人、全局同理，只给 Top N，避免 prompt 过长。
    """
    if not seed_name or not persons:
        return []

    seed_chars = set(seed_name)
    scored = []
    for p in persons:
        pname = p.get("name") or ""
        if not pname:
            continue
        if abs(len(pname) - len(seed_name)) > 1:
            continue
        common = len(seed_chars & set(pname))
        if common == 0:
            continue
        if pname[0] == seed_name[0]:
            common += 2
        scored.append((common, p))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in scored[:limit]]


def _try_local_match_by_name(name, available, ocr_info, match_by_prefix):
    """
    用给定姓名在 available 里做本地精确/模糊匹配，命中则返回结果，否则 None。
    用于：AI 提取出姓名后，先在本地匹配，避免再调 AI。
    """
    if not name:
        return None

    exact = [p for p in available if p["name"] == name]
    if len(exact) == 1:
        return _matched(exact[0], f"{match_by_prefix}(精确)", "llm")
    if len(exact) > 1:
        filtered = _filter_by_fields(
            exact, ocr_info.get("csny"), ocr_info.get("worktime")
        )
        if len(filtered) == 1:
            return _matched(filtered[0], f"{match_by_prefix}(精确+时间)", "llm")
        return {
            "status": "conflict",
            "person": None,
            "candidates": _truncate_candidates(filtered),
            "match_by": f"{match_by_prefix}(重名)",
            "source": "llm",
        }

    fuzzy = [
        p for p in available if name in (p["name"] or "") or (p["name"] or "") in name
    ]
    if len(fuzzy) == 1:
        return _fuzzy(fuzzy[0], f"{match_by_prefix}(模糊)", "llm")
    if len(fuzzy) > 1:
        return {
            "status": "conflict",
            "person": None,
            "candidates": _truncate_candidates(fuzzy),
            "match_by": f"{match_by_prefix}(模糊多选)",
            "source": "llm",
        }
    return None


# ==================== 入口 ====================


def match_person(ocr_info, unit_persons, all_persons, matched_rsids, ocr_text=""):
    """
    分级接力：本单位正则 → 全局正则 → AI 看原文 → AI+近似候选 → AI+本单位全库 → 人工。
    任何一级定出即返回；全部失败返回 not_found 交人工。
    """

    # 第一级：本单位精确/模糊
    result = _match_unit_level(ocr_info, unit_persons, matched_rsids, ocr_text)
    if result:
        return result

    # 第二级：全局精确/模糊
    logger.info(f"本单位未找到 {ocr_info.get('name')}，开始全局检索...")
    result = _match_global_level(ocr_info, all_persons, matched_rsids, ocr_text)
    if result:
        return result

    # 第三级：AI 看原文纠错（不带候选）
    logger.info(f"正则未找到 {ocr_info.get('name')}，交给 AI 从原文纠错...")
    result = _match_ai_extract_name(
        ocr_info, unit_persons, all_persons, matched_rsids, ocr_text
    )
    if result:
        return result

    # 三级都没定出 → 人工
    return {
        "status": "not_found",
        "person": None,
        "candidates": [],
        "match_by": "完全未找到",
        "source": "system",
    }


# ==================== 第一级：本单位 ====================


def _match_unit_level(ocr_info, unit_persons, matched_rsids, ocr_text):
    ocr_name = ocr_info.get("name")
    ocr_csny = ocr_info.get("csny")
    ocr_worktime = ocr_info.get("worktime")
    ocr_idcard = ocr_info.get("idcard")

    available = [p for p in unit_persons if p["RSID"] not in matched_rsids]

    # ① 身份证 —— 唯一才 matched/rule
    if ocr_idcard and len(ocr_idcard) == 18:
        id_match = [p for p in available if p.get("IDCARD") == ocr_idcard]
        if len(id_match) == 1:
            return _matched(id_match[0], "本单位身份证匹配", "rule")

    if not ocr_name:
        return None

    # ② 姓名精确
    exact = [p for p in available if p["name"] == ocr_name]
    if len(exact) == 1:
        return _matched(exact[0], "本单位姓名精确", "rule")
    if len(exact) > 1:
        filtered = _filter_by_fields(exact, ocr_csny, ocr_worktime)
        if len(filtered) == 1:
            return _matched(filtered[0], "本单位精确+时间", "rule")
        return _ask_ai_to_pick(
            ocr_text, ocr_info, filtered if filtered else exact, "本单位重名"
        )

    # ③ 姓名模糊
    fuzzy = [
        p
        for p in available
        if ocr_name in (p["name"] or "") or (p["name"] or "") in ocr_name
    ]
    if len(fuzzy) == 1:
        return _fuzzy(fuzzy[0], "本单位模糊匹配", "rule")
    if len(fuzzy) > 1:
        filtered = _filter_by_fields(fuzzy, ocr_csny, ocr_worktime)
        if len(filtered) == 1:
            return _matched(filtered[0], "本单位模糊+时间", "rule")
        return _ask_ai_to_pick(
            ocr_text, ocr_info, filtered if filtered else fuzzy, "本单位模糊多选"
        )

    return None  # 本级无 → 升级第二级


# ==================== 第二级：全局 ====================


def _match_global_level(ocr_info, all_persons, matched_rsids, ocr_text):
    ocr_name = ocr_info.get("name")
    ocr_csny = ocr_info.get("csny")
    ocr_worktime = ocr_info.get("worktime")

    if not ocr_name:
        return None

    available = [p for p in all_persons if p["RSID"] not in matched_rsids]

    # ④ 全局精确（唯一也交 AI 确认，因为全局是弱证据）
    exact = [p for p in available if p["name"] == ocr_name]
    if len(exact) > 1:
        filtered = _filter_by_fields(exact, ocr_csny, ocr_worktime)
        if len(filtered) == 1:
            return _matched(filtered[0], "全局跨单位+时间", "rule")
        return _ask_ai_to_pick(
            ocr_text, ocr_info, filtered if filtered else exact, "全局重名"
        )

    # ⑤ 全局模糊 —— 非空（哪怕 1 人）直接交 AI
    fuzzy = [
        p
        for p in available
        if ocr_name in (p["name"] or "") or (p["name"] or "") in ocr_name
    ]
    if fuzzy:
        return _ask_ai_to_pick(ocr_text, ocr_info, fuzzy[:10], "全局模糊多选")

    return None  # 本级无 → 升级第三级 AI


# ==================== 第三级：AI 看原文纠错（不带候选） ====================


def _match_ai_extract_name(
    ocr_info, unit_persons, all_persons, matched_rsids, ocr_text
):
    """
    第三级：AI 看 OCR 原文，从原文提取真实姓名（不带候选）。
    提取出姓名后：
      - 先本单位本地精确/模糊匹配；
      - 再全局本地精确/模糊匹配；
      - 都不中 → 进入第四级（AI + 近似候选），再第五级（AI + 本单位全库）。
    """
    logger.info(f"[AI提取姓名] 触发，当前提取的错名字: {ocr_info.get('name')}")

    try:
        extracted_name, reason = ask_qwen_to_extract_name(ocr_text)
    except Exception as e:
        logger.exception("AI 提取姓名异常")
        return {
            "status": "not_found",
            "person": None,
            "candidates": [],
            "match_by": f"AI异常: {str(e)[:60]}",
            "source": "llm_failed",
        }

    if not extracted_name:
        # AI 也提取不出 → 走第四、五级（用原始 ocr_info.name 作种子，聊胜于无）
        return _match_ai_near_and_full(
            ocr_info,
            ocr_info.get("name"),
            unit_persons,
            all_persons,
            matched_rsids,
            ocr_text,
        )

    logger.info(f"[AI提取姓名] 提取到: {extracted_name} ({reason})")

    # 先用提取出的姓名在本地匹配（本单位 → 全局），命中就不调 AI
    unit_available = [p for p in unit_persons if p["RSID"] not in matched_rsids]
    r = _try_local_match_by_name(
        extracted_name, unit_available, ocr_info, "AI提取本单位"
    )
    if r:
        return r

    global_available = [p for p in all_persons if p["RSID"] not in matched_rsids]
    r = _try_local_match_by_name(
        extracted_name, global_available, ocr_info, "AI提取全局"
    )
    if r:
        return r

    # 本地都匹配不上 → 第四级、第五级
    return _match_ai_near_and_full(
        ocr_info, extracted_name, unit_persons, all_persons, matched_rsids, ocr_text
    )


# ==================== 第四级 / 第五级：AI + 近似候选 / AI + 本单位全库 ====================


def _match_ai_near_and_full(
    ocr_info, seed_name, unit_persons, all_persons, matched_rsids, ocr_text
):
    """第四级：AI + 近似候选（种子来自第三级提取的姓名）。
    第五级：AI + 本单位全库（≤600 人）。"""
    unit_available = [p for p in unit_persons if p["RSID"] not in matched_rsids]
    global_available = [p for p in all_persons if p["RSID"] not in matched_rsids]

    # 第四级：AI + 近似候选（先本单位，再全局）
    if seed_name:
        near_unit = _get_near_candidates(seed_name, unit_available, limit=30)
        if near_unit:
            logger.info(f"[第四级] 本单位近似候选 {len(near_unit)} 人，交由 AI...")
            r = _ask_ai_to_pick(ocr_text, ocr_info, near_unit, "本单位近似AI")
            if r and r["status"] == "matched":
                return r

        near_global = _get_near_candidates(seed_name, global_available, limit=30)
        if near_global:
            logger.info(f"[第四级] 全局近似候选 {len(near_global)} 人，交由 AI...")
            r = _ask_ai_to_pick(ocr_text, ocr_info, near_global, "全局近似AI")
            if r and r["status"] == "matched":
                return r

    # 第五级：AI + 本单位全库（≤600 人）
    if 0 < len(unit_available) <= 600:
        logger.info(f"[第五级] 本单位全库 {len(unit_available)} 人，交由 AI...")
        r = _ask_ai_to_pick(ocr_text, ocr_info, unit_available, "本单位全库AI")
        if r and r["status"] == "matched":
            return r

    # 都失败 → 人工
    return {
        "status": "not_found",
        "person": None,
        "candidates": [],
        "match_by": "AI分级兜底均失败,需人工",
        "source": "llm",
    }


# ==================== AI 挑人（统一入口） ====================


def _ask_ai_to_pick(ocr_text, ocr_info, candidates, scene):
    """带候选，交 AI 判断。AI 挑不出 → conflict 交【人工】。"""
    logger.info(f"{scene}，交由 AI 判断...")
    try:
        return ask_qwen_to_match(ocr_text, ocr_info, candidates, scene)
    except Exception:
        logger.exception(f"AI 匹配异常（{scene}）")
        return {
            "status": "conflict",
            "person": None,
            "candidates": _truncate_candidates(candidates),
            "match_by": "AI异常,需人工",
            "source": "llm_failed",
        }


# ==================== 结果构造 ====================


def _matched(person, match_by, source, reason=""):
    return {
        "status": "matched",
        "person": person,
        "candidates": [],
        "match_by": match_by,
        "source": source,
        "qwen_reason": reason,
    }


def _fuzzy(person, match_by, source):
    """模糊唯一 → fuzzy（前端显示"需人工确认"），不是 matched。"""
    return {
        "status": "fuzzy",
        "person": person,
        "candidates": [],
        "match_by": match_by,
        "source": source,
    }


# ==================== 工具 ====================


def _truncate_candidates(candidates, limit=10):
    if not candidates:
        return []
    return [
        {
            "RSID": p.get("RSID"),
            "name": p.get("name") or p.get("XM") or "",
            "CSNY": p.get("CSNY") or "",
            "WORKTIME": p.get("WORKTIME") or "",
            "unit": p.get("unit") or "",
        }
        for p in candidates[:limit]
    ]


def _filter_by_fields(candidates, ocr_csny, ocr_worktime):
    """用出生年月/参工时间过滤多人。过滤后剩 1 人 → 该级 matched/rule（这是设计）。"""
    if not candidates or len(candidates) <= 1:
        return candidates

    result = candidates

    if ocr_csny and len(ocr_csny) >= 4:
        year = ocr_csny[:4]
        filtered = [
            p for p in result if p.get("CSNY") and str(p["CSNY"]).startswith(year)
        ]
        if len(filtered) >= 1:
            result = filtered

    if ocr_worktime and len(ocr_worktime) >= 4:
        year = ocr_worktime[:4]
        filtered = [
            p
            for p in result
            if p.get("WORKTIME") and str(p["WORKTIME"]).startswith(year)
        ]
        if len(filtered) >= 1:
            result = filtered

    return result
