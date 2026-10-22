# ocr_match.py
"""
OCR 人员匹配漏斗：正则 → AI 挑人 → AI 纠错 → 人工（前端）
最终目标：定出 RSID，出口标记 rule / llm / manual
"""

import logging

from .ocr_llm_helper import ask_qwen_to_match, ask_qwen_to_correct

logger = logging.getLogger(__name__)


# ==================== 入口 ====================


def match_person(ocr_info, unit_persons, all_persons, matched_rsids, ocr_text=""):
    """三级漏斗：本单位 → 全局 → AI 纠错。定不出返回 not_found 交人工。"""

    # 第一级：本单位
    result = _match_unit_level(ocr_info, unit_persons, matched_rsids, ocr_text)
    if result:
        return result

    # 第二级：全局（跨单位兜底）
    logger.info(f"本单位未找到 {ocr_info.get('name')}，开始全局检索...")
    result = _match_global_level(ocr_info, all_persons, matched_rsids, ocr_text)
    if result:
        return result

    # 第三级：AI 从原文纠错后重匹
    logger.info(f"正则未找到 {ocr_info.get('name')}，交给 AI 纠错...")
    result = _match_after_ai_correct(ocr_info, all_persons, matched_rsids, ocr_text)
    if result:
        return result

    # AI 也搞不定 → 人工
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

    # ① 身份证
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

    return None


# ==================== 第二级：全局 ====================


def _match_global_level(ocr_info, all_persons, matched_rsids, ocr_text):
    ocr_name = ocr_info.get("name")
    ocr_csny = ocr_info.get("csny")
    ocr_worktime = ocr_info.get("worktime")

    if not ocr_name:
        return None

    available = [p for p in all_persons if p["RSID"] not in matched_rsids]

    # ④ 全局精确
    exact = [p for p in available if p["name"] == ocr_name]
    if len(exact) == 1:
        return _matched(exact[0], "全局跨单位匹配", "rule")
    if len(exact) > 1:
        filtered = _filter_by_fields(exact, ocr_csny, ocr_worktime)
        if len(filtered) == 1:
            return _matched(filtered[0], "全局跨单位+时间", "rule")
        return _ask_ai_to_pick(
            ocr_text, ocr_info, filtered if filtered else exact, "全局重名"
        )

    # ⑤ 全局模糊
    fuzzy = [
        p
        for p in available
        if ocr_name in (p["name"] or "") or (p["name"] or "") in ocr_name
    ]
    if fuzzy:
        return _ask_ai_to_pick(ocr_text, ocr_info, fuzzy[:10], "全局模糊多选")

    return None


# ==================== 第三级：AI 纠错后重匹 ====================


def _match_after_ai_correct(ocr_info, all_persons, matched_rsids, ocr_text):
    """正则未找到时，让 AI 从原文纠正字段，用纠正后的字段重新精确匹配。"""
    logger.info(f"[AI纠错] 触发，当前提取的错名字: {ocr_info.get('name')}")

    try:
        corrected = ask_qwen_to_correct(ocr_text, ocr_info)
    except Exception as e:
        logger.exception("AI 纠错异常")
        return {
            "status": "not_found",
            "person": None,
            "candidates": [],
            "match_by": f"AI异常: {str(e)[:60]}",
            "source": "llm_failed",
        }

    if not corrected:
        return {
            "status": "not_found",
            "person": None,
            "candidates": [],
            "match_by": "AI返回为空",
            "source": "llm",
        }

    corr_name = corrected.get("name")
    corr_csny = corrected.get("csny")
    corr_worktime = corrected.get("worktime")
    corr_idcard = corrected.get("idcard")
    reason = corrected.get("reason", "")

    # 就算没提取到名字，只要有出生年月或参工时间，我们也去搜！
    if not any([corr_name, corr_idcard, corr_csny, corr_worktime]):
        return {
            "status": "not_found",
            "person": None,
            "candidates": [],
            "match_by": "AI没提取出任何有效线索",
            "source": "llm",
        }

    available = [p for p in all_persons if p["RSID"] not in matched_rsids]

    # ① 尝试用 AI 提取的身份证匹配
    if corr_idcard and len(corr_idcard) == 18:
        id_match = [p for p in available if p.get("IDCARD") == corr_idcard]
        if len(id_match) == 1:
            return _matched(id_match[0], "AI纠错(身份证)", "llm", reason)

    # ② 尝试用 AI 提取的名字匹配
    if corr_name:
        exact = [p for p in available if p["name"] == corr_name]
        if len(exact) == 1:
            return _matched(exact[0], "AI纠错(姓名)", "llm", reason)
        if len(exact) > 1:
            filtered = _filter_by_fields(exact, corr_csny, corr_worktime)
            if len(filtered) == 1:
                return _matched(filtered[0], "AI纠错(姓名+时间)", "llm", reason)
            return {
                "status": "conflict",
                "person": None,
                "candidates": _truncate_candidates(filtered),
                "match_by": "AI纠错后仍重名",
                "source": "llm",
                "qwen_reason": reason,
            }

    # ③ 【时间盲搜】如果没名字，直接用出生年月和参工时间去全库盲搜！
    if not corr_name and (corr_csny or corr_worktime):
        time_match = []
        for p in available:
            p_csny = str(p.get("CSNY") or "")
            p_worktime = str(p.get("WORKTIME") or "")

            csny_ok = corr_csny and p_csny and p_csny.startswith(corr_csny[:6])
            worktime_ok = (
                corr_worktime
                and p_worktime
                and p_worktime.startswith(corr_worktime[:6])
            )

            if corr_csny and corr_worktime:
                if csny_ok and worktime_ok:
                    time_match.append(p)
            elif corr_csny:
                if csny_ok:
                    time_match.append(p)
            elif corr_worktime:
                if worktime_ok:
                    time_match.append(p)

        if len(time_match) >= 1:
            # 【修改这里】只要盲搜出了人，不管几个，都不直接匹配，转人工确认
            return {
                "status": "conflict",
                "person": None,
                "candidates": _truncate_candidates(
                    time_match
                ),  # 把盲搜到的人作为备选传给前端
                "match_by": f"AI盲搜出{len(time_match)}人,需确认",
                "source": "llm",
                "qwen_reason": reason,
            }

    return {
        "status": "not_found",
        "person": None,
        "candidates": [],
        "match_by": f"AI提取[{corr_name or '无姓名'}]但无匹配",
        "source": "llm",
    }


# ==================== AI 挑人 ====================


def _ask_ai_to_pick(ocr_text, ocr_info, candidates, scene):
    """正则多选时，让 AI 从候选里挑一个。"""
    logger.info(f"{scene}，交由 AI 判断...")
    try:
        return ask_qwen_to_match(ocr_text, ocr_info, candidates)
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
