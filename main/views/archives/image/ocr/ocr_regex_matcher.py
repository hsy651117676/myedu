"""
this:myedu/main/views/archives/image/ocr/ocr_regex_matcher.py
【职责说明】
1. 从 OCR 原文提取信息（extract_info）。
2. 执行三级漏斗匹配（match_person）。

【核心业务规范】
- 本单位精确唯一 -> matched。
- 全局精确唯一 -> ai。
- 本单位模糊唯一 -> fuzzy。
- 全局模糊非空 -> 交 AI。
- 【强力兜底】AI 纠错提取出名字后，如果全库精确匹配不上，或者名字为空，
  必须用出生年月/参工时间去全库做“时间盲搜”。优先搜本单位，再搜全库。
"""

import re
import logging
from .ocr_ai_client import ask_qwen_to_match, ask_qwen_to_correct

logger = logging.getLogger(__name__)


def extract_info(text):
    if not text:
        return {"name": None, "csny": None, "worktime": None, "idcard": None}
    info = {"name": None, "csny": None, "worktime": None, "idcard": None}
    field_chars = {
        "性",
        "别",
        "出",
        "政",
        "职",
        "文",
        "岗",
        "身",
        "民",
        "年",
        "学",
        "专",
        "技",
        "务",
        "位",
        "类",
        "度",
        "号",
        "科",
        "级",
    }
    field_words = {
        "政治",
        "出生",
        "身份",
        "民族",
        "文化",
        "职务",
        "岗位",
        "专业",
        "年度",
        "学历",
        "面貌",
        "类别",
        "等级",
    }

    name = None
    m = re.search(r"姓名\s*[：:，,\s]*\s*([\u4e00-\u9fa5]{2,4})", text)
    if m:
        name = m.group(1)
    if not name:
        m = re.search(
            r"姓[^\u4e00-\u9fa5]*名[^\u4e00-\u9fa5]*([\u4e00-\u9fa5]{2,4})", text
        )
        if m:
            candidate = m.group(1)
            if len(candidate) == 3 and candidate[-1] in field_chars:
                candidate = candidate[:2]
            elif len(candidate) == 4:
                if candidate[-2:] in field_words:
                    candidate = candidate[:2]
                elif candidate[-1] in field_chars:
                    candidate = candidate[:3]
            name = candidate
    if not name:
        m = re.search(r"([\u4e00-\u9fa5]{2,4})同志", text)
        if m:
            name = m.group(1)
    if not name:
        exclude = {
            "关于",
            "根据",
            "按照",
            "现将",
            "同意",
            "批准",
            "以上",
            "以下",
            "第一",
            "第二",
            "第三",
            "本表",
            "材料",
            "档案",
            "干部",
            "人事",
            "单位",
            "部门",
            "职务",
            "职称",
            "学历",
            "学位",
            "毕业",
            "工作",
            "年度",
            "考核",
            "登记",
            "志愿",
            "申请",
            "审批",
            "报告",
            "通知",
            "团结",
            "政治",
            "党员",
            "团员",
            "群众",
            "中共",
            "民族",
            "汉族",
            "文化",
            "程度",
            "大学",
            "本科",
            "大专",
            "中专",
            "高中",
            "初中",
            "小学",
            "出生",
            "年月",
            "参加",
            "身份",
            "号码",
            "性别",
            "男女",
            "贵州",
            "贵州省",
            "贵州省事",
            "盘州",
            "盘州市",
            "柏果",
            "洒基",
            "事业单位",
            "工作人员",
            "特岗教师",
            "二级教师",
            "教师",
            "班主任",
            "数学",
            "语文",
            "英语",
            "教育教学",
        }
        words = re.findall(r"[\u4e00-\u9fa5]{2,4}", text)
        for w in words:
            if w not in exclude:
                name = w
                break
    info["name"] = name

    m = re.search(
        r"(?:出生年月|出生日期|出生时间)\s*[：:，,\s]*\s*(\d{4})\s*[-.年、,/\s]*\s*(\d{1,2})",
        text,
    )
    if m:
        info["csny"] = m.group(1) + m.group(2).zfill(2)
    m = re.search(
        r"(?:参加工作|参工时间|参加工作时间|加工作时间|参加革命工作|入伍时间|工龄起算)\s*[：:，,\s]*\s*(\d{4})\s*[-.年、,/\s]*\s*(\d{1,2})",
        text,
    )
    if m:
        info["worktime"] = m.group(1) + m.group(2).zfill(2)
    m = re.search(
        r"(?:身份证号|身份证号码|身份证编号|公民身份号码|证件号码)\s*[：:，,\s]*\s*(\d{17}[\dXx])",
        text,
    )
    if not m:
        m = re.search(r"(\d{17}[\dXx])", text)
    if m:
        info["idcard"] = m.group(1)
    return info


def match_person(ocr_info, unit_persons, all_persons, matched_rsids, ocr_text=""):
    result = _match_unit_level(ocr_info, unit_persons, matched_rsids, ocr_text)
    if result:
        return result
    result = _match_global_level(ocr_info, all_persons, matched_rsids, ocr_text)
    if result:
        return result
    result = _match_after_ai_correct(
        ocr_info, unit_persons, all_persons, matched_rsids, ocr_text
    )
    if result:
        return result
    return {
        "status": "not_found",
        "person": None,
        "candidates": [],
        "match_by": "完全未找到",
        "source": "system",
    }


def _match_unit_level(ocr_info, unit_persons, matched_rsids, ocr_text):
    ocr_name, ocr_csny, ocr_worktime, ocr_idcard = (
        ocr_info.get("name"),
        ocr_info.get("csny"),
        ocr_info.get("worktime"),
        ocr_info.get("idcard"),
    )
    available = [p for p in unit_persons if p["RSID"] not in matched_rsids]
    if ocr_idcard and len(ocr_idcard) == 18:
        id_match = [p for p in available if p.get("IDCARD") == ocr_idcard]
        if len(id_match) == 1:
            return _matched(id_match[0], "本单位身份证匹配", "rule")
    if not ocr_name:
        return None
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


def _match_global_level(ocr_info, all_persons, matched_rsids, ocr_text):
    ocr_name, ocr_csny, ocr_worktime = (
        ocr_info.get("name"),
        ocr_info.get("csny"),
        ocr_info.get("worktime"),
    )
    if not ocr_name:
        return None
    available = [p for p in all_persons if p["RSID"] not in matched_rsids]
    exact = [p for p in available if p["name"] == ocr_name]

    if len(exact) > 1:
        filtered = _filter_by_fields(exact, ocr_csny, ocr_worktime)
        if len(filtered) == 1:
            return _matched(filtered[0], "全局跨单位+时间", "rule")
        return _ask_ai_to_pick(
            ocr_text, ocr_info, filtered if filtered else exact, "全局重名"
        )
    elif len(exact) == 1:
        # ★ 核心修改：即使全局全库唯一，也不能直接信！
        # 必须把这个人交给 AI，让 AI 核对出生年月和参工时间对不对得上。
        return _ask_ai_to_pick(ocr_text, ocr_info, exact, "全局唯一，但需AI确认时间")

    fuzzy = [
        p
        for p in available
        if ocr_name in (p["name"] or "") or (p["name"] or "") in ocr_name
    ]
    if fuzzy:
        return _ask_ai_to_pick(ocr_text, ocr_info, fuzzy[:10], "全局模糊多选")
    return None


def _match_after_ai_correct(
    ocr_info, unit_persons, all_persons, matched_rsids, ocr_text
):
    try:
        corrected = ask_qwen_to_correct(ocr_text, ocr_info)
    except Exception as e:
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

    corr_name, corr_csny, corr_worktime, corr_idcard, reason = (
        corrected.get("name"),
        corrected.get("csny"),
        corrected.get("worktime"),
        corrected.get("idcard"),
        corrected.get("reason", ""),
    )
    if not any([corr_name, corr_idcard, corr_csny, corr_worktime]):
        return {
            "status": "not_found",
            "person": None,
            "candidates": [],
            "match_by": "AI没提取出线索",
            "source": "llm",
        }

    available = [p for p in all_persons if p["RSID"] not in matched_rsids]

    if corr_idcard and len(corr_idcard) == 18:
        id_match = [p for p in available if p.get("IDCARD") == corr_idcard]
        if len(id_match) == 1:
            return _matched(id_match[0], "AI纠错(身份证)", "llm", reason)

    if corr_name:
        exact = [p for p in available if p["name"] == corr_name]
        if len(exact) == 1:
            return _matched(exact[0], "AI纠错(姓名)", "llm", reason)
        if len(exact) > 1:
            filtered = _filter_by_fields(exact, corr_csny, corr_worktime)
            if len(filtered) == 1:
                return _matched(filtered[0], "AI纠错(姓名+时间)", "llm", reason)
            return _ask_ai_to_pick(
                ocr_text, ocr_info, filtered if filtered else exact, "AI纠错后仍重名"
            )

    # 时间盲搜：优先搜本单位，再搜全库
    def _do_time_match(pool):
        res = []
        if corr_csny or corr_worktime:
            for p in pool:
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
                        res.append(p)
                elif corr_csny:
                    if csny_ok:
                        res.append(p)
                elif corr_worktime:
                    if worktime_ok:
                        res.append(p)
        return res

    unit_available = [p for p in unit_persons if p["RSID"] not in matched_rsids]
    time_match = _do_time_match(unit_available)
    if time_match:
        logger.info(f"[时间盲搜] 本单位找到 {len(time_match)} 人，交由 AI 确认...")
        return _ask_ai_to_pick(ocr_text, ocr_info, time_match, "本单位时间盲搜后AI判断")

    time_match = _do_time_match(available)
    if len(time_match) > 20:
        logger.warning(f"[时间盲搜] 全库命中 {len(time_match)} 人，数量过多，尝试过滤")
        if corr_name:
            name_filtered = [
                p
                for p in time_match
                if corr_name in (p["name"] or "") or (p["name"] or "") in corr_name
            ]
            if name_filtered:
                time_match = name_filtered
            else:
                time_match = time_match[:20]
        else:
            time_match = time_match[:20]

    if time_match:
        logger.info(f"[时间盲搜] 全库找到 {len(time_match)} 人，交由 AI 确认...")
        return _ask_ai_to_pick(ocr_text, ocr_info, time_match, "全局时间盲搜后AI判断")

    return {
        "status": "not_found",
        "person": None,
        "candidates": [],
        "match_by": f"AI提取[{corr_name or '无姓名'}]及时间，但全库无匹配",
        "source": "llm",
    }


def _ask_ai_to_pick(ocr_text, ocr_info, candidates, scene):
    try:
        return ask_qwen_to_match(ocr_text, ocr_info, candidates)
    except Exception:
        return {
            "status": "conflict",
            "person": None,
            "candidates": _truncate_candidates(candidates),
            "match_by": "AI异常,需人工",
            "source": "llm_failed",
        }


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


def _truncate_candidates(candidates, limit=10):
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
        filtered = [
            p
            for p in result
            if p.get("CSNY") and str(p["CSNY"]).startswith(ocr_csny[:4])
        ]
        if len(filtered) >= 1:
            result = filtered
    if ocr_worktime and len(ocr_worktime) >= 4:
        filtered = [
            p
            for p in result
            if p.get("WORKTIME") and str(p["WORKTIME"]).startswith(ocr_worktime[:4])
        ]
        if len(filtered) >= 1:
            result = filtered
    return result
