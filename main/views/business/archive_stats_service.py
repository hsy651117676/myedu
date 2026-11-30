"""
this: main/views/business/archive_stats_service.py
note:
"""

import logging
from datetime import datetime
from main.utils.retire_utils import extract_year, calc_delay_retire, clean_tids

logger = logging.getLogger(__name__)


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


def build_filter_sql(stat_type, range_name, base_params):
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
        sql_where = "AND (r.WHCD = ? OR r.QUANRIZIXUELI = ? OR r.ZAIZHIXUELI = ?)"
        params.extend([range_name, range_name, range_name])
    elif stat_type == "title":
        sql_where = "AND r.ZYZC = ?"
        params.append(range_name)
    elif stat_type == "pol":
        sql_where = "AND r.ZZMM = ?"
        params.append(range_name)
    elif stat_type == "identity":
        sql_where = "AND r.RYLB = ?"
        params.append(range_name)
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
        SELECT r.RSID, r.XB, r.CSNY, r.WORKTIME, r.ZZMM, r.RYLB, r.WHCD, r.ZYZC, r.ZW,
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
    # 强制初始化未来 5 年，保证 X 轴绝对连续
    retire_stats = {
        str(y): {"name": f"{y}年", "人数": 0, "男": 0, "女": 0}
        for y in range(current_year, current_year + 5)
    }

    edu_stats, title_stats, pol_stats, identity_stats, zw_stats = {}, {}, {}, {}, {}

    for r in rows:
        rsid, xb, csny, worktime, zzmm, rylb, whcd, zyzc, zw, qrz_xl, zz_xl = r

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

        qrz_name = qrz_xl or "未填"
        zz_name = zz_xl or "未填"
        edu_stats.setdefault(qrz_name, {"name": qrz_name, "全日制": 0, "在职": 0})
        edu_stats[qrz_name]["全日制"] += 1
        edu_stats.setdefault(zz_name, {"name": zz_name, "全日制": 0, "在职": 0})
        edu_stats[zz_name]["在职"] += 1

        title_stats[zyzc or "无职称"] = title_stats.get(zyzc or "无职称", 0) + 1
        pol_stats[zzmm or "未知"] = pol_stats.get(zzmm or "未知", 0) + 1
        identity_stats[rylb or "未知"] = identity_stats.get(rylb or "未知", 0) + 1
        zw_stats[zw or "无职务"] = zw_stats.get(zw or "无职务", 0) + 1

        ret_str = calc_delay_retire(csny, xb, rylb)
        if ret_str:
            ret_year = int(ret_str[:4])
            ret_month = int(ret_str[4:6])
            if current_year <= ret_year < (current_year + 5):
                if ret_year > current_year or (
                    ret_year == current_year and ret_month >= current_month
                ):
                    year_key = str(ret_year)
                    if year_key in retire_stats:
                        retire_stats[year_key]["人数"] += 1
                        if is_m:
                            retire_stats[year_key]["男"] += 1
                        elif is_f:
                            retire_stats[year_key]["女"] += 1

    def fmt_dict(d, is_single=True):
        if is_single:
            return [
                {"name": k, "人数": v}
                for k, v in sorted(d.items(), key=lambda x: x[1], reverse=True)
            ]
        return [
            v
            for k, v in sorted(
                d.items(), key=lambda x: x[1]["全日制"] + x[1]["在职"], reverse=True
            )
            if v["全日制"] + v["在职"] > 0
        ]

    return {
        "summary": summary,
        "age": [v for k, v in age_stats.items() if v["人数"] > 0],
        "work": [v for k, v in work_stats.items() if v["人数"] > 0],
        "edu": fmt_dict(edu_stats, False),
        "title": fmt_dict(title_stats),
        "pol": fmt_dict(pol_stats),
        "identity": fmt_dict(identity_stats),
        "zw": fmt_dict(zw_stats)[:10],
        # 【修改】保留所有未来 5 年，确保 X 轴连续不缺失
        "retire": list(retire_stats.values()),
    }
