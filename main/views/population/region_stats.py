"""
this:myedu/main/views/population/region_stats.py
功能说明：
"""

import logging
from django.contrib.auth.decorators import login_required
from main.cache import redis_cache as cache
from django.http import JsonResponse
from django.shortcuts import render
from main.utils import query_dict

logger = logging.getLogger(__name__)
DB = "POPULATION_DB"
CACHE_TIMEOUT = 600

# =========================================================
# 核心口径：统一定义“在世”，只看人员状态是否为“正常”
# =========================================================
ALIVE_COND = "LTRIM(RTRIM(PersonStatus)) = '正常'"

# 统计口径收敛到盘州市子树：库内 B_region 已扩到全国 7.9 万行，
# 大屏是盘州专题，若不限制会把全国 4.4 万个乡镇都算进来。
PANZHOU_COND = "name_all LIKE N'贵州省/六盘水市/盘州市/%'"

# 周岁计算（与前端 calcAge 一致：先比年份，再看是否过了生日）
AGE_EXPR = """
    DATEDIFF(YEAR, BirthDate, GETDATE())
      - CASE WHEN DATEADD(YEAR, DATEDIFF(YEAR, BirthDate, GETDATE()), BirthDate) > GETDATE()
             THEN 1 ELSE 0 END
"""


@login_required
def page(request):
    return render(request, "population/region_stats.html")


@login_required
def overview_api(request):
    cache_key = "stats:overview"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(cached)

    try:
        # 保留原口径：overview 只统计“有家庭住址”的在世人口
        pop = query_dict(
            f"""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '女' THEN 1 ELSE 0 END) AS female,
                SUM(CASE WHEN region_id IS NOT NULL THEN 1 ELSE 0 END) AS matched,
                SUM(CASE WHEN region_id IS NULL THEN 1 ELSE 0 END) AS unmatched
            FROM B_population
            WHERE {ALIVE_COND}
              AND HomeAddress IS NOT NULL AND LTRIM(RTRIM(HomeAddress)) <> ''
            """,
            db_alias=DB,
        )[0]

        reg = query_dict(
            f"""
            SELECT
                SUM(CASE WHEN level = 4 AND {PANZHOU_COND} THEN 1 ELSE 0 END) AS town_cnt,
                SUM(CASE WHEN level = 5 AND {PANZHOU_COND} THEN 1 ELSE 0 END) AS village_cnt
            FROM B_region
            """,
            db_alias=DB,
        )[0]

        result = {
            "code": 0,
            "data": {
                "total": pop["total"] or 0,
                "male": pop["male"] or 0,
                "female": pop["female"] or 0,
                "matched": pop["matched"] or 0,
                "unmatched": pop["unmatched"] or 0,
                "town_cnt": reg["town_cnt"] or 0,
                "village_cnt": reg["village_cnt"] or 0,
            },
        }
        cache.set(cache_key, result, CACHE_TIMEOUT)
        return JsonResponse(result)

    except Exception as e:
        logger.error(f"总览统计失败: {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
def town_api(request):
    cache_key = "stats:town"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(cached)

    try:
        rows = query_dict(
            f"""
            SELECT
                r.id          AS town_region_id,
                r.short_name  AS town_name,
                r.code        AS town_code,
                COUNT(b.RSID) AS total,
                SUM(CASE WHEN LTRIM(RTRIM(b.Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(b.Gender)) = '女' THEN 1 ELSE 0 END) AS female
            FROM B_region r
            LEFT JOIN (
                SELECT p.RSID, p.Gender, p.PersonStatus,
                       CASE WHEN p.region_level = 4 THEN p.region_id
                            WHEN p.region_level = 5 THEN vr.pid END AS town_region_id
                FROM B_population p
                LEFT JOIN B_region vr ON vr.id = p.region_id AND p.region_level = 5
                WHERE p.region_level IN (4, 5)
            ) b ON b.town_region_id = r.id AND {ALIVE_COND.replace("PersonStatus", "b.PersonStatus")}
            WHERE r.level = 4 AND r.{PANZHOU_COND}
            GROUP BY r.id, r.short_name, r.code
            ORDER BY r.code
            """,
            db_alias=DB,
        )

        unmatched = query_dict(
            f"SELECT COUNT(*) AS c FROM B_population WHERE region_id IS NULL AND {ALIVE_COND}",
            db_alias=DB,
        )
        unmatched_count = unmatched[0]["c"] if unmatched else 0

        result = {
            "code": 0,
            "data": [
                {
                    "town_region_id": r["town_region_id"],
                    "town_name": r["town_name"],
                    "town_code": r["town_code"],
                    "total": r["total"] or 0,
                    "male": r["male"] or 0,
                    "female": r["female"] or 0,
                }
                for r in rows
            ],
            "unmatched": unmatched_count,
        }
        cache.set(cache_key, result, CACHE_TIMEOUT)
        return JsonResponse(result)

    except Exception as e:
        logger.error(f"乡镇统计失败: {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
def drill_api(request):
    town_region_id = request.GET.get("town_region_id")
    if not town_region_id:
        return JsonResponse({"code": 400, "msg": "缺少 town_region_id"})
    try:
        town_region_id = int(town_region_id)
    except ValueError:
        return JsonResponse({"code": 400, "msg": "town_region_id 参数错误"})

    cache_key = f"stats:drill:{town_region_id}"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(cached)

    try:
        rows = query_dict(
            f"""
            SELECT
                r.id           AS village_region_id,
                r.short_name   AS village_name,
                r.code         AS village_code,
                r.old_full_name,
                COUNT(b.RSID)  AS total,
                SUM(CASE WHEN LTRIM(RTRIM(b.Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(b.Gender)) = '女' THEN 1 ELSE 0 END) AS female
            FROM B_region r
            LEFT JOIN B_population b ON b.region_id = r.id AND b.region_level = 5 AND {ALIVE_COND.replace("PersonStatus", "b.PersonStatus")}
            WHERE r.pid = ? AND r.level = 5
            GROUP BY r.id, r.short_name, r.code, r.old_full_name
            ORDER BY total DESC
            """,
            (town_region_id,),
            db_alias=DB,
        )

        # 镇级汇总：原有口径为“该镇全部在世人口”（含已分到村的 + 仅落镇级的）。
        # 新模型下村级记录的 region_id 指向村本身，需把“本级落镇”与“下属各村”两部分合并，
        # 才能等于原来的 WHERE town_id = ?。
        town_summary = query_dict(
            f"""
            SELECT 
                COUNT(*) AS total,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '女' THEN 1 ELSE 0 END) AS female
            FROM B_population
            WHERE {ALIVE_COND}
              AND (
                    (region_id = ? AND region_level = 4)
                 OR (region_level = 5 AND region_id IN (
                        SELECT id FROM B_region WHERE pid = ? AND level = 5
                    ))
              )
            """,
            (town_region_id, town_region_id),
            db_alias=DB,
        )[0]

        # 仅落镇级（未分村）：与原 WHERE town_id = ? AND village_id IS NULL 等价
        town_only = query_dict(
            f"SELECT COUNT(*) AS c FROM B_population WHERE region_id = ? AND region_level = 4 AND {ALIVE_COND}",
            (town_region_id,),
            db_alias=DB,
        )
        town_only_count = town_only[0]["c"] if town_only else 0

        result = {
            "code": 0,
            "data": [
                {
                    "village_region_id": r["village_region_id"],
                    "village_name": r["village_name"],
                    "village_code": r["village_code"],
                    "old_full_name": r["old_full_name"],
                    "total": r["total"] or 0,
                    "male": r["male"] or 0,
                    "female": r["female"] or 0,
                }
                for r in rows
            ],
            "town_only": town_only_count,
            "summary": {
                "total": town_summary["total"] or 0,
                "male": town_summary["male"] or 0,
                "female": town_summary["female"] or 0,
            },
        }
        cache.set(cache_key, result, CACHE_TIMEOUT)
        return JsonResponse(result)

    except Exception as e:
        logger.error(f"下钻统计失败: {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
def analysis_data_api(request):
    type_val = request.GET.get("type", "all")
    obj_id = request.GET.get("id")

    # 白名单 + 参数校验
    if type_val not in ("all", "town", "village"):
        type_val = "all"
    if type_val in ("town", "village"):
        if not obj_id:
            return JsonResponse({"code": 400, "msg": "缺少 id"})
        try:
            obj_id = int(obj_id)
        except (TypeError, ValueError):
            return JsonResponse({"code": 400, "msg": "id 参数错误"})

    cache_key = f"stats:analysis:{type_val}:{obj_id or 'all'}"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(cached)

    try:
        where_clause = f"WHERE {ALIVE_COND}"
        params = []
        title = "盘州市人口结构分析"

        if type_val == "town":
            # 镇级分析：原口径 AND town_id = ? 覆盖全镇（含已分村人口），
            # 新模型下合并“本级落镇 + 下属各村”，保持口径不变。
            where_clause += (
                " AND ((region_id = ? AND region_level = 4) OR "
                "(region_level = 5 AND region_id IN "
                "(SELECT id FROM B_region WHERE pid = ? AND level = 5)))"
            )
            params.append(obj_id)
            params.append(obj_id)
            t = query_dict(
                "SELECT short_name FROM B_region WHERE id = ?", (obj_id,), db_alias=DB
            )
            if t:
                title = f"{t[0]['short_name']} 人口结构分析"
        elif type_val == "village":
            where_clause += " AND region_id = ? AND region_level = 5"
            params.append(obj_id)
            v = query_dict(
                "SELECT v.short_name, t.short_name AS town_name "
                "FROM B_region v LEFT JOIN B_region t ON v.pid = t.id WHERE v.id = ?",
                (obj_id,),
                db_alias=DB,
            )
            if v:
                full = (
                    f"{v[0]['town_name']} / {v[0]['short_name']}"
                    if v[0]["town_name"]
                    else v[0]["short_name"]
                )
                title = f"{full} 人口结构分析"

        base_sql = f"""
            SELECT 
                COUNT(*) AS total,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '女' THEN 1 ELSE 0 END) AS female
            FROM B_population {where_clause}
        """
        base = query_dict(base_sql, tuple(params), db_alias=DB)[0]

        # 核心修改：0-80岁每1岁一档，81岁以上每5岁一档
        age_sql = f"""
            SELECT
                CASE 
                    -- 0到80岁：每一岁独立一档
                    WHEN age BETWEEN 0 AND 80 THEN CAST(age AS VARCHAR) + '岁'
                    -- 81岁以上：每5岁一档
                    WHEN age BETWEEN 81 AND 85 THEN '81-85岁'
                    WHEN age BETWEEN 86 AND 90 THEN '86-90岁'
                    WHEN age BETWEEN 91 AND 95 THEN '91-95岁'
                    WHEN age >= 96 THEN '96岁及以上'
                    ELSE '未知'
                END AS age_group,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '女' THEN 1 ELSE 0 END) AS female,
                COUNT(*) AS total
            FROM (
                SELECT Gender, {AGE_EXPR} AS age
                FROM B_population
                {where_clause} AND BirthDate IS NOT NULL
            ) AS sub
            GROUP BY 
                CASE 
                    WHEN age BETWEEN 0 AND 80 THEN CAST(age AS VARCHAR) + '岁'
                    WHEN age BETWEEN 81 AND 85 THEN '81-85岁'
                    WHEN age BETWEEN 86 AND 90 THEN '86-90岁'
                    WHEN age BETWEEN 91 AND 95 THEN '91-95岁'
                    WHEN age >= 96 THEN '96岁及以上'
                    ELSE '未知'
                END
            ORDER BY 
                -- 按真实的数字年龄排序，0, 1, 2... 80, 81-85
                MIN(CASE WHEN age BETWEEN 0 AND 80 THEN age ELSE 999 END),
                MIN(age)
        """
        ages = query_dict(age_sql, tuple(params), db_alias=DB)

        result = {
            "code": 0,
            "title": title,
            "base": {
                "total": base["total"] or 0,
                "male": base["male"] or 0,
                "female": base["female"] or 0,
            },
            "ages": [
                {
                    "age_group": r["age_group"],
                    "male": r["male"] or 0,
                    "female": r["female"] or 0,
                    "total": r["total"] or 0,
                }
                for r in ages
            ],
        }
        cache.set(cache_key, result, CACHE_TIMEOUT)
        return JsonResponse(result)

    except Exception as e:
        logger.error(f"结构分析失败: {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})
