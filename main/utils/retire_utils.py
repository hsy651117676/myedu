"""
退休算法
this:myedu/main/utils/retire_utils.py
note: 渐进式延迟法定退休年龄 + 弹性提前/延迟，三种口径一次算清
"""

from datetime import datetime

# 三种口径 ---------------------------------------------------------------
# 不延迟   ：按原法定退休年龄那天退（男 60、女干部 55、女工人 50）
# 法定     ：渐进式延迟后的法定退休时间（男→63、女干部→58、女工人→55）
# 弹性延迟 ：法定退休时间再延最多 36 个月（需与单位协商一致）
BASIS_ORIGINAL = "不延迟"
BASIS_LEGAL = "法定"
BASIS_FLEX = "弹性延迟"
RETIRE_BASES = (BASIS_ORIGINAL, BASIS_LEGAL, BASIS_FLEX)

FLEX_MAX_MONTHS = 36  # 弹性提前/延迟最长 3 年


def _parse_birth(birth_str):
    """出生年月归一成 (年, 月)，认 1980-01 / 1980.1 / 198001 / 19800101 等写法。"""
    if not birth_str:
        return None
    s = str(birth_str).replace("-", "").replace("/", "").replace(".", "").replace(" ", "")
    if len(s) < 6:
        return None
    try:
        year, month = int(s[:4]), int(s[4:6])
    except ValueError:
        return None
    if not 1 <= month <= 12:
        return None
    if not 1900 <= year <= datetime.now().year:
        return None
    return year, month


def _is_worker(position):
    """人员身份（JRSJ）里含"工勤"的是工人，按原 50 岁算；其余按干部 55 岁。"""
    s = str(position or "")
    return "工勤" in s or "工人" in s


def _shift(year, month, months):
    """年月 + 月数，返回 'YYYYMM'。"""
    total = year * 12 + (month - 1) + months
    return f"{total // 12}{total % 12 + 1:02d}"


def calc_retire_times(birth_str, gender, position):
    """
    一次算出三种口径的预计退休时间。

    返回 {"不延迟": "203005", "法定": "203109", "弹性延迟": "203409"}；
    出生年月判不出时返回 {}（不猜）。

    渐进延迟节奏（2025年1月1日起施行）：
      男    每 4 个月延 1 个月，封顶 36 个月 → 63 岁
      女干部 每 4 个月延 1 个月，封顶 36 个月 → 58 岁
      女工人 每 2 个月延 1 个月，封顶 60 个月 → 55 岁
    弹性提前最长 3 年但不得低于原法定年龄，因延迟上限正好 3 年，
    所以"提前"最早只能退到原法定年龄那天，即"不延迟"这一档。
    """
    bm = _parse_birth(birth_str)
    if not bm:
        return {}
    birth_year, birth_month = bm

    if gender == "女" and _is_worker(position):
        original_age, step_div, cap, start_year = 50, 2, 60, 1975
    elif gender == "女":
        original_age, step_div, cap, start_year = 55, 4, 36, 1970
    else:
        original_age, step_div, cap, start_year = 60, 4, 36, 1965

    base_months = (birth_year - start_year) * 12 + (birth_month - 1)
    if step_div == 2:
        delay_months = max(0, base_months // 2 + 1)
    else:
        delay_months = 0 if base_months <= 0 else (base_months - 1) // 4 + 1
    delay_months = min(delay_months, cap)

    original = _shift(birth_year + original_age, birth_month, 0)
    legal = _shift(birth_year + original_age, birth_month, delay_months)
    flex = _shift(birth_year + original_age, birth_month, delay_months + FLEX_MAX_MONTHS)
    return {BASIS_ORIGINAL: original, BASIS_LEGAL: legal, BASIS_FLEX: flex}


def calc_delay_retire(birth_str, gender, position):
    """渐进式延迟退休算法（只取"法定"这一档，保留给旧调用方）。"""
    return calc_retire_times(birth_str, gender, position).get(BASIS_LEGAL)


def extract_year(val):
    """从各种格式中提取年份，如 2001-03-10, 199305, 200103"""
    if not val:
        return None
    s = str(val).replace("-", "").replace("/", "").replace(" ", "")
    if len(s) >= 4 and s[:4].isdigit():
        y = int(s[:4])
        if 1900 <= y <= datetime.now().year:
            return y
    return None


def clean_tids(tids):
    """清洗传入的部门ID脏数据"""
    if not tids:
        return []
    return list(
        set(
            str(t)
            for t in tids
            if t is not None and str(t).strip() != "" and str(t).lower() != "none"
        )
    )
