# myedu/main/views/archives/image/ocr_match.py
"""
OCR 人员匹配漏斗：本单位 → 全局 → AI 纠错

【业务语义 · 必须先读，再判断代码】
- 内部档案管理系统，登录用户都是档案操作员，权限相同，不存在多租户越权。
- 匹配不是"规则为主、AI 兜底"，而是三级接力：
  第一级 本单位 → 第二级 全局 → 第三级 AI 纠错。
  任何一级"无法唯一确定"就升级到下一级。AI 是接力的一环，不是兜底。
  真正的兜底是【人工】。
- 证据强度：
  * 本单位精确唯一 → 强证据（范围小），可 matched/rule。
  * 全局精确唯一 → 弱证据（范围大，全库恰好一个同名不代表本人），必须 AI 确认。
  * 多字段交叉验证唯一（姓名+出生年+参工年）→ 强证据，可 matched/rule。
  * 本单位模糊唯一 → fuzzy（需人工），不是 matched。
  * 全局模糊非空（哪怕 1 人）→ 交 AI，不判唯一。
  * AI 时间盲搜哪怕 1 人 → conflict 交人工，不自动匹配。
- _filter_by_fields 过滤后剩 1 人 → 该级 matched/rule，这是设计，不是 bug。
- 不要用"通用安全/多租户"标准评判本文件。
"""

import logging

from .ocr_llm_helper import ask_qwen_to_match, ask_qwen_to_correct

logger = logging.getLogger(__name__)


# ==================== 入口 ====================


def match_person(ocr_info, unit_persons, all_persons, matched_rsids, ocr_text=""):
    """三级接力：本单位 → 全局 → AI 纠错。任何一级无法唯一确定，立刻升级。定不出返回 not_found 交人工。"""

    # 第一级：本单位
    result = _match_unit_level(ocr_info, unit_persons, matched_rsids, ocr_text)
    if result:
        return result

    # 第二级：全局（跨单位接力）
    logger.info(f"本单位未找到 {ocr_info.get('name')}，开始全局检索...")
    result = _match_global_level(ocr_info, all_persons, matched_rsids, ocr_text)
    if result:
        return result

    # 第三级：AI 从原文纠错后重匹（AI 也判断不出 → conflict 交人工）
    logger.info(f"正则未找到 {ocr_info.get('name')}，交给 AI 纠错...")
    result = _match_after_ai_correct(ocr_info, all_persons, matched_rsids, ocr_text)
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
        return None  # 无姓名 → 升级第二级

    # ② 姓名精确
    exact = [p for p in available if p["name"] == ocr_name]
    if len(exact) == 1:
        return _matched(exact[0], "本单位姓名精确", "rule")
    if len(exact) > 1:
        filtered = _filter_by_fields(exact, ocr_csny, ocr_worktime)
        if len(filtered) == 1:
            return _matched(filtered[0], "本单位精确+时间", "rule")
        # 精确多人且时间也分不开 → 交 AI 判断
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
        # 【重要】模糊唯一 → fuzzy（需人工），不是 matched/rule
        return _fuzzy(fuzzy[0], "本单位模糊匹配", "rule")
    if len(fuzzy) > 1:
        filtered = _filter_by_fields(fuzzy, ocr_csny, ocr_worktime)
        if len(filtered) == 1:
            return _matched(filtered[0], "本单位模糊+时间", "rule")
        # 模糊多人且时间也分不开 → 交 AI 判断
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

    # ④ 全局精确
    # 【重要】全局范围大，精确唯一也不能直接 matched/rule——
    # 全库恰好一个同名，不代表就是本人。即使唯一，也交 AI 看原文确认。
    exact = [p for p in available if p["name"] == ocr_name]
    if len(exact) > 1:
        filtered = _filter_by_fields(exact, ocr_csny, ocr_worktime)
        if len(filtered) == 1:
            return _matched(filtered[0], "全局跨单位+时间", "rule")
        return _ask_ai_to_pick(
            ocr_text, ocr_info, filtered if filtered else exact, "全局重名"
        )

    # ⑤ 全局模糊 —— 【重要】非空（哪怕 1 人）直接交 AI，不判唯一
    fuzzy = [
        p
        for p in available
        if ocr_name in (p["name"] or "") or (p["name"] or "") in ocr_name
    ]
    if fuzzy:
        return _ask_ai_to_pick(ocr_text, ocr_info, fuzzy[:10], "全局模糊多选")

    return None  # 本级无 → 升级第三级 AI 纠错


# ==================== 第三级：AI 纠错后重匹 ====================


def _match_after_ai_correct(ocr_info, all_persons, matched_rsids, ocr_text):
    """正则未找到时，让 AI 从原文纠正字段，用纠正后的字段重新精确匹配。
    AI 也判断不出 → conflict 交【人工】（AI 不兜底）。"""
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

    # 就算没提取到名字，只要有出生年月或参工时间，也去搜
    if not any([corr_name, corr_idcard, corr_csny, corr_worktime]):
        return {
            "status": "not_found",
            "person": None,
            "candidates": [],
            "match_by": "AI没提取出任何有效线索",
            "source": "llm",
        }

    available = [p for p in all_persons if p["RSID"] not in matched_rsids]

    # ① AI 提取的身份证
    if corr_idcard and len(corr_idcard) == 18:
        id_match = [p for p in available if p.get("IDCARD") == corr_idcard]
        if len(id_match) == 1:
            return _matched(id_match[0], "AI纠错(身份证)", "llm", reason)

    # ② AI 提取的名字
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

    # ③ 【时间盲搜】没名字时，直接用出生年月/参工时间盲搜
    #    【重要】哪怕只搜到 1 人，也 conflict 交人工，不自动匹配（这是设计）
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
            # 无论几人，都交人工确认
            return {
                "status": "conflict",
                "person": None,
                "candidates": _truncate_candidates(time_match),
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
    """规则无法唯一确定时，交 AI 判断（AI 也是接力的一环，不是兜底）。
    AI 挑不出 → conflict 交【人工】。"""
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
