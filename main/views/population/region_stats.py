import logging
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from main.utils import query_dict

logger = logging.getLogger(__name__)
DB = "POPULATION_DB"
CACHE_TIMEOUT = 600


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
        pop = query_dict(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '女' THEN 1 ELSE 0 END) AS female,
                SUM(CASE WHEN town_id IS NOT NULL THEN 1 ELSE 0 END) AS matched,
                SUM(CASE WHEN town_id IS NULL THEN 1 ELSE 0 END) AS unmatched
            FROM B_population
            WHERE (DeathDate IS NULL OR LTRIM(RTRIM(DeathDate)) = '')
              AND HomeAddress IS NOT NULL AND LTRIM(RTRIM(HomeAddress)) <> ''
            """,
            db_alias=DB,
        )[0]

        reg = query_dict(
            """
            SELECT
                SUM(CASE WHEN level = 4 THEN 1 ELSE 0 END) AS town_cnt,
                SUM(CASE WHEN level = 5 THEN 1 ELSE 0 END) AS village_cnt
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
            """
            SELECT
                r.id          AS town_id,
                r.short_name  AS town_name,
                r.code        AS town_code,
                COUNT(b.RSID) AS total,
                SUM(CASE WHEN LTRIM(RTRIM(b.Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(b.Gender)) = '女' THEN 1 ELSE 0 END) AS female
            FROM B_region r
            LEFT JOIN B_population b ON b.town_id = r.id 
                                    AND (b.DeathDate IS NULL OR LTRIM(RTRIM(b.DeathDate)) = '')
            WHERE r.level = 4
            GROUP BY r.id, r.short_name, r.code
            ORDER BY r.code
            """,
            db_alias=DB,
        )

        unmatched = query_dict(
            "SELECT COUNT(*) AS c FROM B_population WHERE town_id IS NULL AND (DeathDate IS NULL OR LTRIM(RTRIM(DeathDate)) = '')",
            db_alias=DB,
        )
        unmatched_count = unmatched[0]["c"] if unmatched else 0

        result = {
            "code": 0,
            "data": [
                {
                    "town_id": r["town_id"],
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
    town_id = request.GET.get("town_id")
    if not town_id:
        return JsonResponse({"code": 400, "msg": "缺少 town_id"})

    try:
        town_id = int(town_id)
    except ValueError:
        return JsonResponse({"code": 400, "msg": "town_id 参数错误"})

    cache_key = f"stats:drill:{town_id}"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(cached)

    try:
        # 修复性别字段带空格的问题，并统计出具体的村数据
        rows = query_dict(
            """
            SELECT
                r.id           AS village_id,
                r.short_name   AS village_name,
                r.code         AS village_code,
                r.old_full_name,
                COUNT(b.RSID)  AS total,
                SUM(CASE WHEN LTRIM(RTRIM(b.Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(b.Gender)) = '女' THEN 1 ELSE 0 END) AS female
            FROM B_region r
            LEFT JOIN B_population b ON b.village_id = r.id 
                                    AND (b.DeathDate IS NULL OR LTRIM(RTRIM(b.DeathDate)) = '')
            WHERE r.pid = ? AND r.level = 5
            GROUP BY r.id, r.short_name, r.code, r.old_full_name
            ORDER BY total DESC
            """,
            (town_id,),
            db_alias=DB,
        )

        # 新增：算出该乡镇的总体汇总数据
        town_summary = query_dict(
            """
            SELECT 
                COUNT(*) AS total,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '女' THEN 1 ELSE 0 END) AS female
            FROM B_population
            WHERE town_id = ? AND (DeathDate IS NULL OR LTRIM(RTRIM(DeathDate)) = '')
            """,
            (town_id,),
            db_alias=DB,
        )[0]

        town_only = query_dict(
            "SELECT COUNT(*) AS c FROM B_population WHERE town_id = ? AND village_id IS NULL AND (DeathDate IS NULL OR LTRIM(RTRIM(DeathDate)) = '')",
            (town_id,),
            db_alias=DB,
        )
        town_only_count = town_only[0]["c"] if town_only else 0

        result = {
            "code": 0,
            "data": [
                {
                    "village_id": r["village_id"],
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

    cache_key = f"stats:analysis:{type_val}:{obj_id or 'all'}"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(cached)

    try:
        where_clause = "WHERE DeathDate IS NULL"
        params = []
        title = "盘州市人口结构分析"

        if type_val == "town" and obj_id:
            where_clause += " AND town_id = ?"
            params.append(int(obj_id))
            t = query_dict(
                "SELECT short_name FROM B_region WHERE id = ?", (obj_id,), db_alias=DB
            )
            if t:
                title = f"{t[0]['short_name']} 人口结构分析"
        elif type_val == "village" and obj_id:
            where_clause += " AND village_id = ?"
            params.append(int(obj_id))
            v = query_dict(
                "SELECT short_name FROM B_region WHERE id = ?", (obj_id,), db_alias=DB
            )
            if v:
                title = f"{v[0]['short_name']} 人口结构分析"

        base_sql = f"""
            SELECT 
                COUNT(*) AS total,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '女' THEN 1 ELSE 0 END) AS female
            FROM B_population {where_clause}
        """
        base = query_dict(base_sql, tuple(params), db_alias=DB)[0]

        age_sql = f"""
            SELECT
                CASE 
                    WHEN age BETWEEN 0 AND 2 THEN '0-2岁'
                    WHEN age BETWEEN 3 AND 5 THEN '3-5岁'
                    WHEN age BETWEEN 6 AND 11 THEN '6-11岁'
                    WHEN age BETWEEN 12 AND 14 THEN '12-14岁'
                    WHEN age BETWEEN 15 AND 17 THEN '15-17岁'
                    WHEN age BETWEEN 18 AND 21 THEN '18-21岁'
                    WHEN age BETWEEN 22 AND 40 THEN '22-40岁'
                    WHEN age BETWEEN 41 AND 55 THEN '41-55岁'
                    WHEN age BETWEEN 56 AND 60 THEN '56-60岁'
                    WHEN age BETWEEN 61 AND 70 THEN '61-70岁'
                    WHEN age BETWEEN 71 AND 80 THEN '71-80岁'
                    WHEN age >= 81 THEN '81岁以上'
                    ELSE '未知'
                END AS age_group,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '男' THEN 1 ELSE 0 END) AS male,
                SUM(CASE WHEN LTRIM(RTRIM(Gender)) = '女' THEN 1 ELSE 0 END) AS female,
                COUNT(*) AS total
            FROM (
                SELECT Gender, YEAR(GETDATE()) - YEAR(BirthDate) AS age
                FROM B_population
                {where_clause} AND BirthDate IS NOT NULL
            ) AS sub
            GROUP BY 
                CASE 
                    WHEN age BETWEEN 0 AND 2 THEN '0-2岁'
                    WHEN age BETWEEN 3 AND 5 THEN '3-5岁'
                    WHEN age BETWEEN 6 AND 11 THEN '6-11岁'
                    WHEN age BETWEEN 12 AND 14 THEN '12-14岁'
                    WHEN age BETWEEN 15 AND 17 THEN '15-17岁'
                    WHEN age BETWEEN 18 AND 21 THEN '18-21岁'
                    WHEN age BETWEEN 22 AND 40 THEN '22-40岁'
                    WHEN age BETWEEN 41 AND 55 THEN '41-55岁'
                    WHEN age BETWEEN 56 AND 60 THEN '56-60岁'
                    WHEN age BETWEEN 61 AND 70 THEN '61-70岁'
                    WHEN age BETWEEN 71 AND 80 THEN '71-80岁'
                    WHEN age >= 81 THEN '81岁以上'
                    ELSE '未知'
                END
            ORDER BY 
                MIN(CASE 
                    WHEN age BETWEEN 0 AND 2 THEN 1
                    WHEN age BETWEEN 3 AND 5 THEN 2
                    WHEN age BETWEEN 6 AND 11 THEN 3
                    WHEN age BETWEEN 12 AND 14 THEN 4
                    WHEN age BETWEEN 15 AND 17 THEN 5
                    WHEN age BETWEEN 18 AND 21 THEN 6
                    WHEN age BETWEEN 22 AND 40 THEN 7
                    WHEN age BETWEEN 41 AND 55 THEN 8
                    WHEN age BETWEEN 56 AND 60 THEN 9
                    WHEN age BETWEEN 61 AND 70 THEN 10
                    WHEN age BETWEEN 71 AND 80 THEN 11
                    WHEN age >= 81 THEN 12
                    ELSE 13
                END)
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
