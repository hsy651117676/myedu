"""
this: main/views/business/archive_stats_service.py
note:
"""

import logging
from datetime import datetime
from main.utils.retire_utils import (
    RETIRE_BASES,
    calc_retire_times,
    clean_tids,
    extract_year,
)
from main.utils.zhicheng import (
    ALIASES as ZC_ALIASES,
    EXTRA_ALIASES as ZC_EXTRA_ALIASES,
    EXTRA_SERIES as ZC_EXTRA_SERIES,
    LEVELS as ZC_LEVELS,
    NAME_LEVEL as ZC_NAME_LEVEL,
    NO_TITLE,
    NO_TITLE_VALUES as ZC_NO_TITLE_VALUES,
    UNDECIDED,
    UNDECIDED_VALUES as ZC_UNDECIDED_VALUES,
    names_of_level,
    stats_bucket,
    stats_sub_label,
)
from main.utils.xueli import (
    KNOWN_RAW_VALUES,
    STATS_LEVELS,
    XUELI_EMPTY,
    ZZ_HINTS,
    aliases_for_range,
    normalize_xueli,
    stats_label,
    stats_sub,
)

logger = logging.getLogger(__name__)

# 人员身份（RS_INFO.JRSJ）：5 类，固定顺序展示，未填写单列"未知"
JRSJ_LEVELS = ["专业技术岗位", "管理岗位", "工勤岗位", "公务员岗位", "其他岗位"]
# 人员状态（RS_INFO.RYLB）：5 类，固定顺序展示，未填写单列"未知"
RYLB_LEVELS = ["在职", "离退", "转出", "死亡", "其他"]
UNKNOWN = "未知"


def _enum_filter_sql(field, range_name):
    """
    单个枚举字段的下钻：等值匹配原值；"未知"匹配空值。
    空值判断用 ISNULL+TRIM，和统计聚合时的归一保持一致。
    """
    expr = f"LTRIM(RTRIM(ISNULL(r.{field},'')))"
    if range_name == UNKNOWN:
        return f"AND {expr} = ''", []
    return f"AND {expr} = ?", [range_name]


def get_full_tree(cursor):
    cursor.execute("""
        SELECT p.bm AS TID, p.BMMC AS TNAME, COUNT(DISTINCT u.RSID) AS CNT
        FROM DEPART p
        INNER JOIN DEPART c ON p.bm = c.PID
        INNER JOIN USERS_DEPARTMENT u ON c.bm = u.DEPARTMENTID
        WHERE p.PID = -1
        GROUP BY p.bm, p.BMMC
        ORDER BY CNT DESC
    """)
    groups = [
        {"tid": r[0], "tname": r[1], "count": r[2], "children": []}
        for r in cursor.fetchall()
    ]

    cursor.execute("""
        SELECT p.bm AS PID, c.bm AS TID, c.BMMC AS TNAME, COUNT(DISTINCT u.RSID) AS CNT
        FROM DEPART p
        INNER JOIN DEPART c ON p.bm = c.PID
        INNER JOIN USERS_DEPARTMENT u ON c.bm = u.DEPARTMENTID
        WHERE p.PID = -1
        GROUP BY p.bm, c.bm, c.BMMC
    """)
    children_map = {}
    for r in cursor.fetchall():
        pid = r[0]
        if pid not in children_map:
            children_map[pid] = []
        children_map[pid].append({"tid": r[1], "tname": r[2], "count": r[3]})

    for g in groups:
        g["children"] = children_map.get(g["tid"], [])

    total = sum(g["count"] for g in groups)
    return {"groups": groups, "total": total}


def get_unit_stats(cursor, tids):
    tids = clean_tids(tids)
    if not tids:
        return []
    placeholders = ",".join(["?"] * len(tids))
    cursor.execute(
        f"SELECT bm FROM DEPART WHERE bm IN ({placeholders}) AND PID = -1", tids
    )
    group_tids = set(str(r[0]) for r in cursor.fetchall())

    expanded = []
    for tid in tids:
        if str(tid) in group_tids:
            cursor.execute("SELECT bm FROM DEPART WHERE PID = ?", (tid,))
            expanded.extend(str(r[0]) for r in cursor.fetchall())
        else:
            expanded.append(str(tid))

    expanded = clean_tids(expanded)
    if not expanded:
        return []

    placeholders = ",".join(["?"] * len(expanded))
    cursor.execute(
        f"""
        SELECT d.bm AS TID, d.BMMC AS TNAME, COUNT(DISTINCT u.RSID) AS CNT
        FROM DEPART d
        INNER JOIN USERS_DEPARTMENT u ON d.bm = u.DEPARTMENTID
        WHERE d.bm IN ({placeholders})
        GROUP BY d.bm, d.BMMC
        ORDER BY CNT DESC
    """,
        expanded,
    )
    return [{"tid": r[0], "tname": r[1], "人数": r[2]} for r in cursor.fetchall()]


def get_persons_by_tid(cursor, tid):
    cursor.execute("SELECT PID FROM DEPART WHERE bm = ?", (tid,))
    row = cursor.fetchone()

    if row and str(row[0]) == "-1":
        cursor.execute(
            """
            SELECT r.RSID, r.XM, r.XB, r.CSNY, r.ZZMM, r.JOBUNIT, r.RYBH
            FROM RS_INFO r
            INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID
            INNER JOIN DEPART d ON u.DEPARTMENTID = d.bm
            WHERE d.PID = ?
            ORDER BY r.RSID
        """,
            (tid,),
        )
    else:
        cursor.execute(
            """
            SELECT r.RSID, r.XM, r.XB, r.CSNY, r.ZZMM, r.JOBUNIT, r.RYBH
            FROM RS_INFO r
            INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID
            WHERE u.DEPARTMENTID = ?
            ORDER BY r.RSID
        """,
            (tid,),
        )
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, r)) for r in cursor.fetchall()]


def _edu_filter_sql(range_name):
    """
    学历下钻：图表上的档名要能命中库里新旧各种写法（三个学历字段任一命中即算）。

    库里学历是自由文本，可能同时存在"研究生/硕士研究生""大学/大学本科""专科/大学专科"
    "中专师范类/中师"等写法，统一走 main.utils.xueli 的别名表。
    点"中专"（合计）时把师范类、非师范类、以及判不出师范属性的"中专/技校"都算进去；
    点"中专师范类"这类具体档时只算该档，避免下钻名单和柱状图人数对不上。
    """
    if range_name == "中专" or normalize_xueli(range_name):
        variants = aliases_for_range(range_name)
        ph = ",".join(["?"] * len(variants))
        cond = f"(r.WHCD IN ({ph}) OR r.QUANRIZIXUELI IN ({ph}) OR r.ZAIZHIXUELI IN ({ph}))"
        return f"AND {cond}", variants * 3

    if range_name == XUELI_EMPTY:
        cond = (
            "((r.WHCD IS NULL OR LTRIM(RTRIM(r.WHCD))='')"
            " OR (r.QUANRIZIXUELI IS NULL OR LTRIM(RTRIM(r.QUANRIZIXUELI))='')"
            " OR (r.ZAIZHIXUELI IS NULL OR LTRIM(RTRIM(r.ZAIZHIXUELI))=''))"
        )
        return f"AND {cond}", []

    # 其他：有值但不是任何可识别的写法（脏数据）
    # 注意要排除归到"中专"的笼统写法（中专/技校/中技…），否则下钻人数和柱状图对不上
    ph = ",".join(["?"] * len(KNOWN_RAW_VALUES))
    parts, params = [], []
    for f in ("WHCD", "QUANRIZIXUELI", "ZAIZHIXUELI"):
        not_zz = " AND ".join(
            [f"LTRIM(RTRIM(ISNULL(r.{f},''))) NOT LIKE ?" for _ in ZZ_HINTS]
        )
        parts.append(
            f"(LTRIM(RTRIM(ISNULL(r.{f},'')))<>'' AND r.{f} NOT IN ({ph}) AND {not_zz})"
        )
        params.extend(KNOWN_RAW_VALUES)
        params.extend([f"%{h}%" for h in ZZ_HINTS])
    return f"AND ({' OR '.join(parts)})", params


def _raw_values_of_name(name):
    """
    规范职称名 → 库里可能出现的全部写法（规范名本身 + 指向它的全部别名）。
    点"高级教师"时要能命中库里的"中学高级教师""小中高""高级教师（小）"。
    "未定级""无职称"两档的分项本身就是库里的原写法，直接返回自身。
    """
    out = [name]
    for alias, canon in ZC_ALIASES.items():
        if canon == name and alias not in out:
            out.append(alias)
    for alias, canon in ZC_EXTRA_ALIASES.items():
        if canon == name and alias not in out:
            out.append(alias)
    return out


def _title_filter_sql(range_name, sub_name=""):
    """
    职称下钻，两级：
      一级 range_name = 5 个级别之一 / 未定级 / 无职称，命中该档下所有写法
                        （点"副高级"要能捞到"中学高级教师""小中高""高级教师（小学）"）
      二级 sub_name   = 该档分项里的具体名称，再收窄到这一种职称
    两者都给时以二级为准。
    """
    expr = "LTRIM(RTRIM(ISNULL(r.ZYZC,'')))"

    # 二级：具体职称名称
    if sub_name:
        if sub_name == "未填写":
            return f"AND {expr} = ''", []
        raws = _raw_values_of_name(sub_name)
        ph = ",".join(["?"] * len(raws))
        return f"AND {expr} IN ({ph})", raws

    if range_name in ZC_EXTRA_SERIES:
        names = [n for items in ZC_EXTRA_SERIES[range_name].values() for n in items]
        aliases = [k for k, v in ZC_EXTRA_ALIASES.items() if v in names]
        vals = list(dict.fromkeys(names + aliases))
        ph = ",".join(["?"] * len(vals))
        return f"AND {expr} IN ({ph})", vals

    if range_name == NO_TITLE:
        ph = ",".join(["?"] * len(ZC_NO_TITLE_VALUES))
        return f"AND ({expr}='' OR {expr} IN ({ph}))", list(ZC_NO_TITLE_VALUES)
    if range_name in ZC_LEVELS:
        names = names_of_level(range_name)
        ph = ",".join(["?"] * len(names))
        return f"AND {expr} IN ({ph})", names
    # 未定级：有值、不是"无职称"、也不在任何已知写法里（见习期、试用期、判不出的脏写法）
    # 注意：这里的排除表不能带 ZC_UNDECIDED_VALUES（见习期/试用期…），
    # 否则"未定级"档的柱高（stats_bucket 把它算进未定级）会和明细人数对不上。
    known = list(ZC_NAME_LEVEL.keys()) + list(ZC_ALIASES.keys())
    known += list(ZC_NO_TITLE_VALUES)
    known += [
        n for items in ZC_EXTRA_SERIES.values() for sub in items.values() for n in sub
    ]
    known += list(ZC_EXTRA_ALIASES.keys())
    known = list(dict.fromkeys(known))
    ph = ",".join(["?"] * len(known))
    return f"AND {expr}<>'' AND {expr} NOT IN ({ph})", known


def build_filter_sql(stat_type, range_name, base_params, sub_name=""):
    sql_where = ""
    params = list(base_params)
    ranges = {
        "35岁以下": (0, 35),
        "36-40岁": (36, 40),
        "41-45岁": (41, 45),
        "46-50岁": (46, 50),
        "51-55岁": (51, 55),
        "56-60岁": (56, 60),
        "60岁以上": (61, 200),
        "5年以下": (0, 5),
        "6-10年": (6, 10),
        "11-15年": (11, 15),
        "16-20年": (16, 20),
        "21-25年": (21, 25),
        "26-30年": (26, 30),
        "30年以上": (31, 60),
    }

    if stat_type == "age" and range_name != "未知":
        lo, hi = ranges.get(range_name, (0, 200))
        sql_where = f"AND TRY_CAST(LEFT(r.CSNY,4) AS INT) BETWEEN YEAR(GETDATE())-{hi} AND YEAR(GETDATE())-{lo}"
    elif stat_type == "age" and range_name == "未知":
        sql_where = "AND (r.CSNY IS NULL OR r.CSNY = '' OR TRY_CAST(LEFT(r.CSNY,4) AS INT) IS NULL)"
    elif stat_type == "work" and range_name != "未知":
        lo, hi = ranges.get(range_name, (0, 60))
        sql_where = f"AND TRY_CAST(LEFT(r.WORKTIME,4) AS INT) BETWEEN YEAR(GETDATE())-{hi} AND YEAR(GETDATE())-{lo}"
    elif stat_type == "work" and range_name == "未知":
        sql_where = "AND (r.WORKTIME IS NULL OR r.WORKTIME = '' OR TRY_CAST(LEFT(r.WORKTIME,4) AS INT) IS NULL)"
    elif stat_type == "edu":
        sql_where, edu_params = _edu_filter_sql(range_name)
        params.extend(edu_params)
    elif stat_type == "title":
        sql_where, title_params = _title_filter_sql(range_name, sub_name)
        params.extend(title_params)
    elif stat_type == "pol":
        sql_where = "AND r.ZZMM = ?"
        params.append(range_name)
    elif stat_type == "identity":
        # 人员身份（JRSJ），不是人员状态
        sql_where, enum_params = _enum_filter_sql("JRSJ", range_name)
        params.extend(enum_params)
    elif stat_type == "status":
        # 人员状态（RYLB）：在职/离退/转出/死亡/其他
        sql_where, enum_params = _enum_filter_sql("RYLB", range_name)
        params.extend(enum_params)
    elif stat_type == "zw":
        sql_where = "AND r.ZW = ?"
        params.append(range_name)

    return sql_where, params


def get_all_dimensions_stats(cursor, unit_tids):
    unit_tids = clean_tids(unit_tids)
    if not unit_tids:
        return {}

    placeholders = ",".join(["?"] * len(unit_tids))
    cursor.execute(
        f"""
        SELECT r.RSID, r.XB, r.CSNY, r.WORKTIME, r.ZZMM, r.RYLB, r.JRSJ, r.WHCD, r.ZYZC, r.ZW,
               r.QUANRIZIXUELI, r.ZAIZHIXUELI
        FROM RS_INFO r
        INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID
        WHERE u.DEPARTMENTID IN ({placeholders})
    """,
        unit_tids,
    )
    rows = cursor.fetchall()

    current_year = datetime.now().year
    current_month = datetime.now().month

    summary = {"总人数": 0, "男": 0, "女": 0, "性别未知": 0}
    age_ranges = [
        "35岁以下",
        "36-40岁",
        "41-45岁",
        "46-50岁",
        "51-55岁",
        "56-60岁",
        "60岁以上",
        "未知",
    ]
    work_ranges = [
        "5年以下",
        "6-10年",
        "11-15年",
        "16-20年",
        "21-25年",
        "26-30年",
        "30年以上",
        "未知",
    ]

    age_stats = {k: {"name": k, "人数": 0, "男": 0, "女": 0} for k in age_ranges}
    work_stats = {k: {"name": k, "人数": 0, "男": 0, "女": 0} for k in work_ranges}
    # 强制初始化未来 5 年，保证 X 轴绝对连续；三档口径各一套（不延迟 / 法定 / 弹性延迟）
    retire_stats = {
        basis: {
            str(y): {"name": f"{y}年", "人数": 0, "男": 0, "女": 0}
            for y in range(current_year, current_year + 5)
        }
        for basis in RETIRE_BASES
    }

    edu_stats, title_stats, pol_stats, identity_stats, status_stats, zw_stats = (
        {},
        {},
        {},
        {},
        {},
        {},
    )

    for r in rows:
        rsid, xb, csny, worktime, zzmm, rylb, jrsj, whcd, zyzc, zw, qrz_xl, zz_xl = r

        summary["总人数"] += 1
        is_m, is_f = xb == "男", xb == "女"
        if is_m:
            summary["男"] += 1
        elif is_f:
            summary["女"] += 1
        else:
            summary["性别未知"] += 1

        by = extract_year(csny)
        age_key = "未知"
        if by:
            age = current_year - by
            if age <= 35:
                age_key = "35岁以下"
            elif age <= 40:
                age_key = "36-40岁"
            elif age <= 45:
                age_key = "41-45岁"
            elif age <= 50:
                age_key = "46-50岁"
            elif age <= 55:
                age_key = "51-55岁"
            elif age <= 60:
                age_key = "56-60岁"
            else:
                age_key = "60岁以上"
        age_stats[age_key]["人数"] += 1
        if is_m:
            age_stats[age_key]["男"] += 1
        elif is_f:
            age_stats[age_key]["女"] += 1

        wy = extract_year(worktime)
        work_key = "未知"
        if wy:
            wage = current_year - wy
            if wage <= 5:
                work_key = "5年以下"
            elif wage <= 10:
                work_key = "6-10年"
            elif wage <= 15:
                work_key = "11-15年"
            elif wage <= 20:
                work_key = "16-20年"
            elif wage <= 25:
                work_key = "21-25年"
            elif wage <= 30:
                work_key = "26-30年"
            else:
                work_key = "30年以上"
        work_stats[work_key]["人数"] += 1
        if is_m:
            work_stats[work_key]["男"] += 1
        elif is_f:
            work_stats[work_key]["女"] += 1

        # 学历统计：按 7 档聚合（中专师范类/非师范类合并成"中专"），中专另给分项
        qrz_name = stats_label(qrz_xl)
        zz_name = stats_label(zz_xl)

        qrz_row = edu_stats.setdefault(
            qrz_name, {"name": qrz_name, "全日制": 0, "在职": 0, "分项": {}}
        )
        qrz_row["全日制"] += 1
        qrz_sub = stats_sub(qrz_xl)
        if qrz_sub:
            qrz_row["分项"][qrz_sub] = qrz_row["分项"].get(qrz_sub, 0) + 1

        zz_row = edu_stats.setdefault(
            zz_name, {"name": zz_name, "全日制": 0, "在职": 0, "分项": {}}
        )
        zz_row["在职"] += 1
        zz_sub = stats_sub(zz_xl)
        if zz_sub:
            zz_row["分项"][zz_sub] = zz_row["分项"].get(zz_sub, 0) + 1

        # 职称：按 5 个级别归档（不看行业），档内记名称分项；未定级/无职称单列
        zc_label, zc_sub = stats_bucket(zyzc)
        zc_row = title_stats.setdefault(zc_label, {"人数": 0, "分项": {}})
        zc_row["人数"] += 1
        if zc_sub:
            zc_row["分项"][zc_sub] = zc_row["分项"].get(zc_sub, 0) + 1
        else:
            # 未定级 / 无职称 两档没有规范名可分，就按库里的原写法记分项，
            # 这样点进去能看清"未定级"里到底是见习期、高级工还是判不出的写法
            raw_sub = stats_sub_label(zyzc) or "未填写"
            zc_row["分项"][raw_sub] = zc_row["分项"].get(raw_sub, 0) + 1
        pol_stats[zzmm or UNKNOWN] = pol_stats.get(zzmm or UNKNOWN, 0) + 1

        # 人员身份（JRSJ）与人员状态（RYLB）是两个字段，不能混用
        jrsj_key = (jrsj or "").strip() or UNKNOWN
        identity_stats[jrsj_key] = identity_stats.get(jrsj_key, 0) + 1
        rylb_key = (rylb or "").strip() or UNKNOWN
        status_stats[rylb_key] = status_stats.get(rylb_key, 0) + 1

        zw_stats[zw or "无职务"] = zw_stats.get(zw or "无职务", 0) + 1

        # 退休测算按人员身份（JRSJ）判干部/工人：工勤岗位女性按原 50 岁算；
        # 三种口径（不延迟/法定/弹性延迟）各记一套，前端切换看差异
        for basis, ret_str in calc_retire_times(csny, xb, jrsj).items():
            if not ret_str:
                continue
            bucket = retire_stats.get(basis)
            if not bucket:
                continue
            ret_year = int(ret_str[:4])
            ret_month = int(ret_str[4:6])
            if current_year <= ret_year < (current_year + 5):
                if ret_year > current_year or (
                    ret_year == current_year and ret_month >= current_month
                ):
                    year_key = str(ret_year)
                    if year_key in bucket:
                        bucket[year_key]["人数"] += 1
                        if is_m:
                            bucket[year_key]["男"] += 1
                        elif is_f:
                            bucket[year_key]["女"] += 1

    def fmt_dict(d):
        return [
            {"name": k, "人数": v}
            for k, v in sorted(d.items(), key=lambda x: x[1], reverse=True)
        ]

    def fmt_enum(d, levels):
        """
        人员身份 / 人员状态：5 个固定档位按业务顺序排（不在 5 类里的脏值按人数垫后），
        未填写的单列"未知"放最后，不并入任何一类。
        """
        idx = {name: i for i, name in enumerate(levels)}
        items = [(k, v) for k, v in d.items() if v > 0]
        items.sort(
            key=lambda x: (
                idx.get(x[0], len(levels) + (1 if x[0] == UNKNOWN else 0)),
                -x[1],
            )
        )
        return [{"name": k, "人数": v} for k, v in items]

    def fmt_title(d):
        """
        职称按级别 高 → 低 排（未定级、无职称垫底），档内给名称分项。
        库里的写法五花八门（中学高级教师、小中高、一级教师（小学）），
        这里统一归到级别上，"副高里到底有多少人是高级教师"看分项。
        """
        order = {lv: i for i, lv in enumerate(ZC_LEVELS)}
        order["管理岗位"] = len(ZC_LEVELS)
        order["公务员"] = len(ZC_LEVELS) + 1
        order["工勤技能岗位"] = len(ZC_LEVELS) + 2
        order[UNDECIDED] = len(ZC_LEVELS) + 3
        order[NO_TITLE] = len(ZC_LEVELS) + 4
        rows = sorted(d.items(), key=lambda x: order.get(x[0], 99))
        out = []
        for name, v in rows:
            if v["人数"] <= 0:
                continue
            item = {"name": name, "人数": v["人数"]}
            if v["分项"]:
                item["分项"] = dict(sorted(v["分项"].items(), key=lambda x: -x[1]))
            out.append(item)
        return out

    def fmt_edu(d):
        """
        学历按层次 高 → 低 排（未填/其他垫底）。
        "中专"一行带分项：师范类 / 非师范类 / 未分（旧库只写"中专""技校"等判不出的）。
        """
        rows = [v for v in d.values() if v["全日制"] + v["在职"] > 0]
        rows.sort(key=lambda v: (-STATS_LEVELS.get(v["name"], 0), v["name"]))
        out = []
        for v in rows:
            item = {
                "name": v["name"],
                "全日制": v["全日制"],
                "在职": v["在职"],
            }
            if v["分项"]:
                item["分项"] = dict(sorted(v["分项"].items(), key=lambda x: -x[1]))
            out.append(item)
        return out

    return {
        "summary": summary,
        "age": [v for k, v in age_stats.items() if v["人数"] > 0],
        "work": [v for k, v in work_stats.items() if v["人数"] > 0],
        "edu": fmt_edu(edu_stats),
        "title": fmt_title(title_stats),
        "pol": fmt_dict(pol_stats),
        "identity": fmt_enum(identity_stats, JRSJ_LEVELS),
        "status": fmt_enum(status_stats, RYLB_LEVELS),
        "zw": fmt_dict(zw_stats)[:10],
        # 【修改】保留所有未来 5 年，确保 X 轴连续不缺失；三档口径分别给
        "retire": {basis: list(rows.values()) for basis, rows in retire_stats.items()},
    }
