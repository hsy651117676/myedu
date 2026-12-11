"""
字符串处理工具
this:myedu/main/utils/string_utils.py
note:
"""


def safe_str(value, default=""):
    """安全转字符串"""
    if value is None:
        return default
    return str(value)


def truncate(value, max_len=50, suffix="..."):
    """截断字符串"""
    s = safe_str(value)
    if len(s) <= max_len:
        return s
    return s[:max_len] + suffix


def wrap_text(text, max_width=50, indent_width=18):
    if not text:
        return ""

    lines = text.strip().split("\n")
    result = []

    for line in lines:
        line = line.strip()
        if not line:
            continue

        if len(line) <= max_width:
            result.append(line)
            continue

        result.append(line[:max_width])
        remaining = line[max_width:]

        indent = " " * indent_width
        while remaining:
            result.append(indent + remaining[:max_width])
            remaining = remaining[max_width:]

    return "\n".join(result)


# ==================== 身份证校验 ====================

_ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_CHECK_CODES = "10X98765432"


def validate_idcard(idcard):
    """
    严格校验 18 位身份证号（格式 + 出生日期 + 校验码）。

    返回 (is_valid: bool, msg: str)
    """
    import re
    from datetime import datetime

    idcard = safe_str(idcard).strip().upper()

    if len(idcard) != 18:
        return False, "身份证号必须为18位"
    if not re.match(r"^\d{17}[\dX]$", idcard):
        return False, "身份证号格式错误（前17位为数字，末位为数字或X）"

    try:
        birth = datetime.strptime(idcard[6:14], "%Y%m%d")
    except ValueError:
        return False, "身份证号中的出生日期无效"
    if birth.year < 1900 or birth > datetime.now():
        return False, "身份证号中的出生日期超出合理范围"

    total = sum(int(idcard[i]) * _ID_WEIGHTS[i] for i in range(17))
    if _ID_CHECK_CODES[total % 11] != idcard[17]:
        return False, "身份证号校验码错误"

    return True, ""
