"""
学历口径
this: myedu/main/utils/xueli.py
功能：定义学历 8 档（库里存的规范值）、层次排序、统计分档（中专合计 + 分项），
      供人员基本信息、档案统计与后续 fix_xueli 清洗共用。
mssql: RS_INFO.WHCD, RS_INFO.QUANRIZIXUELI, RS_INFO.ZAIZHIXUELI
note:
  1. 存量口径就是 8 档：博士研究生 / 硕士研究生 / 大学本科 / 大学专科 /
     中专师范类 / 中专非师范类 / 高中 / 初中及以下。
     中专两类层次相同（都是中专），但库里分两个值存。
  2. 统计时"中专师范类""中专非师范类"合并成"中专"一根柱，同时给出分项字数，
     看得到总数也看得到分项（未分师范的中专旧值单列"未分"）。
  3. 旧字典的"大学""专科"、异体写法（中师/大专/研究生 等）统一经 LEGACY_ALIASES 归一，
     存量清洗由 manage.py fix_xueli 完成（默认 dry-run）。
"""

# ==================== 8 档（库里存的规范值） ====================

# 档名 → 层次值（越大越高）。顺序即下拉顺序：高 → 低。
XUELI_LEVELS = {
    "博士研究生": 7,
    "硕士研究生": 6,
    "大学本科": 5,
    "大学专科": 4,
    "中专师范类": 3,
    "中专非师范类": 3,
    "高中": 2,
    "初中及以下": 1,
}

# 下拉/校验用的全部选项
XUELI_OPTIONS = list(XUELI_LEVELS)

# ==================== 统计分档 ====================

# 统计里中专两根柱合并成一根，档位共 7 个
STATS_GROUP = {
    "中专师范类": "中专",
    "中专非师范类": "中专",
}

# 统计档名 → 层次值（含"中专"合计），统计图按这个排序
STATS_LEVELS = {}
for _name, _rank in XUELI_LEVELS.items():
    STATS_LEVELS[STATS_GROUP.get(_name, _name)] = _rank

# 中专的分项名
ZZ_SF = "中专师范类"
ZZ_FF = "中专非师范类"
ZZ_UNKNOWN = "未分师范类"   # 旧库里只写"中专/技校"等、判不出师范属性的

# 统计兜底类目
XUELI_EMPTY = "未填"
XUELI_OTHER = "其他"

# 判"是不是中专"用的关键字（用于把笼统旧值算进中专合计）
ZZ_HINTS = ("中专", "中技", "技校", "技工学校", "中等专业")

# ==================== 旧值 / 异体写法归一 ====================

# 规范值 → 可识别的原始写法（含规范值本身）。
# 迁移 SQL 与统计下钻的 IN 过滤都从这里取，保证"库里旧值"和"新字典值"都能命中。
LEGACY_ALIASES = {
    "博士研究生": ["博士研究生", "博士", "博士研究生毕业"],
    "硕士研究生": ["硕士研究生", "硕士", "研究生", "硕士研究生毕业"],
    # 旧字典的"大学"即本科
    "大学本科": ["大学本科", "大学", "本科", "大学本科毕业"],
    # 旧字典的"专科"
    "大学专科": ["大学专科", "专科", "大专", "高职", "专科毕业"],
    # 师范类：中师=中等师范学校
    "中专师范类": [
        "中专师范类",
        "中专（师范类）",
        "中专师范",
        "中师",
        "师范学校",
        "中等师范学校",
    ],
    "中专非师范类": ["中专非师范类", "中专（非师范类）", "中专非师范"],
    "高中": ["高中", "普通高中", "高中毕业"],
    "初中及以下": ["初中及以下", "初中", "初中以下", "小学", "未上学", "文盲"],
}

# 扁平化：原始写法 → 规范值
_NORMALIZE_MAP = {
    alias: value for value, aliases in LEGACY_ALIASES.items() for alias in aliases
}

# 全部可识别的原始写法（用于"其他"档的反向过滤）
KNOWN_RAW_VALUES = sorted(_NORMALIZE_MAP)

# 中专合计下钻要命中的全部写法：两类规范值 + 判不出师范属性的笼统旧值
ZZ_GROUP_ALIASES = (
    LEGACY_ALIASES["中专师范类"]
    + LEGACY_ALIASES["中专非师范类"]
    + ["中专", "中技", "技校", "技工学校", "中等专业学校"]
)

# 归一后仍需人工核实的项
NEEDS_REVIEW = {
    "研究生": "旧值不区分博/硕，默认归硕士研究生；如本人为博士，请人工改为博士研究生",
    "大学": "旧值'大学'按干部履历表口径即大学本科",
    "专科": "旧值'专科'按干部履历表口径即大学专科",
}


def _clean(value) -> str:
    """去空白（含全角空格）、去首尾，非字符串统一转字符串。"""
    if value is None:
        return ""
    return str(value).strip().replace(" ", "").replace("\u3000", "")


def normalize_xueli(value):
    """
    任意学历写法 → 8 档规范值；无法识别返回 None，空值也返回 None。
    带其它括注的写法（如"研究生（硕士）"）先去掉括注再试一次。
    注意：只写"中专"的判不出师范属性，这里返回 None，由 stats_sub 归"未分师范类"，
          清洗时单列出来人工确认，不替用户猜。
    """
    s = _clean(value)
    if not s:
        return None
    if s in _NORMALIZE_MAP:
        return _NORMALIZE_MAP[s]
    cut = s.split("（")[0].split("(")[0]
    if cut and cut != s and cut in _NORMALIZE_MAP:
        return _NORMALIZE_MAP[cut]
    return None


def is_zhongzhuan(value) -> bool:
    """是否属于中专（含判不出师范属性的笼统写法）。"""
    s = _clean(value)
    return any(h in s for h in ZZ_HINTS)


def xueli_level(value) -> int:
    """取层次值（越大越高），无法识别返回 0。中专两类（含笼统写法）都是 3。"""
    value = normalize_xueli(value)
    if value:
        return XUELI_LEVELS.get(value, 0)
    return XUELI_LEVELS["中专师范类"] if is_zhongzhuan(value) else 0


def xueli_level_name(value):
    """取统计档名（7 档，中专两类合并成"中专"）。"""
    value = normalize_xueli(value)
    if not value:
        return None
    return STATS_GROUP.get(value, value)


def highest_xueli(*values):
    """多个学历取最高，返回规范值；全部无法识别返回 None。"""
    best, best_level = None, 0
    for v in values:
        lv = xueli_level(v)
        if lv > best_level:
            best, best_level = normalize_xueli(v), lv
    return best


def aliases_of(value):
    """规范值 → 可命中的原始写法列表（用于 SQL IN）。"""
    return LEGACY_ALIASES.get(value, [value])


def aliases_for_range(range_name):
    """
    统计下钻的档名 → 原始写法列表。
    支持三种：8 档值（如中专师范类）、统计档名（如中专，两类都算）、以及其它写法。
    """
    level = normalize_xueli(range_name)
    if level:
        return aliases_of(level)
    if _clean(range_name) == "中专":
        return ZZ_GROUP_ALIASES
    return [range_name]


def stats_sub(value):
    """中专的分项名（师范类/非师范类/未分）；非中专返回 None。"""
    norm = normalize_xueli(value)
    if norm in ("中专师范类", "中专非师范类"):
        return norm
    if is_zhongzhuan(value):
        return ZZ_UNKNOWN
    return None


def stats_label(value) -> str:
    """
    统计档名：能归一的给 7 档名（中专合并），笼统中专旧值也算"中专"，
    空值给"未填"，其余识别不了的给"其他"。
    """
    norm = normalize_xueli(value)
    if norm:
        return STATS_GROUP.get(norm, norm)
    if is_zhongzhuan(value):
        return "中专"
    return XUELI_EMPTY if not _clean(value) else XUELI_OTHER
