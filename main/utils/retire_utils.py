"""
退休算法
this:myedu/main/utils/retire_utils.py
note:
"""

from datetime import datetime


def calc_delay_retire(birth_str, gender, position):
    """渐进式延迟退休算法"""
    if not birth_str:
        return None
    birth_str = str(birth_str).replace("-", "").replace("/", "").replace(" ", "")
    if len(birth_str) < 6:
        return None
    try:
        birth_year = int(birth_str[:4])
        birth_month = int(birth_str[4:6])
    except ValueError:
        return None

    if birth_month < 1 or birth_month > 12:
        return None

    is_worker = "工勤" in str(position) or "工人" in str(position)

    if gender == "男":
        person_type, original_age = 1, 60
    elif gender == "女" and is_worker:
        person_type, original_age = 3, 50
    elif gender == "女":
        person_type, original_age = 2, 55
    else:
        person_type, original_age = 1, 60

    if person_type == 1:
        base_months = (birth_year - 1965) * 12 + (birth_month - 1)
        delay_months = 0 if base_months <= 0 else (base_months - 1) // 4 + 1
        delay_months = min(delay_months, 36)
    elif person_type == 2:
        base_months = (birth_year - 1970) * 12 + (birth_month - 1)
        delay_months = 0 if base_months <= 0 else (base_months - 1) // 4 + 1
        delay_months = min(delay_months, 36)
    else:
        base_months = (birth_year - 1975) * 12 + (birth_month - 1)
        delay_months = base_months // 2 + 1
        delay_months = min(delay_months, 60)

    orig_year = birth_year + original_age
    total_months = orig_year * 12 + (birth_month - 1) + delay_months
    ret_year = total_months // 12
    ret_month = (total_months % 12) + 1

    return f"{ret_year}{ret_month:02d}"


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
