"""
this: myedu/main/views/population/region_manage.py
html: myedu/templates/population/region_manage.html
行政区划管理视图
功能：提供盘州市-乡镇-村居的树形结构查询、节点增删改、启用/停用，以及供人员表单使用的级联下拉树接口。
"""

import logging
import json
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from main.utils import query_dict, execute_sql

logger = logging.getLogger(__name__)
DB = "POPULATION_DB"
CACHE_TIMEOUT = 600


@login_required
def page(request):
    return render(request, "population/region_manage.html")


@login_required
def tree_api(request):
    try:
        # 补全所有需要的字段
        regions = query_dict(
            """
            SELECT id, pid, code, level, short_name, full_name, 
                   old_name, old_full_name, history, 
                   resident_pop, resident_household, male_pop, female_pop, 
                   remark, is_active, sort_order 
            FROM B_region 
            ORDER BY sort_order ASC, id ASC
            """,
            db_alias=DB,
        )

        tree = []
        lookup = {}

        for r in regions:
            # 兼容 NULL 的情况
            r["is_active"] = (
                bool(r["is_active"]) if r["is_active"] is not None else True
            )
            r["children"] = []
            lookup[r["id"]] = r

        for r in regions:
            pid = r["pid"]
            if pid == 0:
                tree.append(r)
            else:
                if pid in lookup:
                    lookup[pid]["children"].append(r)

        return JsonResponse({"code": 0, "data": tree})
    except Exception as e:
        logger.error(f"获取区划树失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
def cascader_api(request):
    cache_key = "region:cascader_tree"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(cached)

    try:
        # 【核心修复】加上 level 字段
        regions = query_dict(
            "SELECT id, pid, level, short_name as label FROM B_region WHERE is_active = 1 OR is_active IS NULL ORDER BY sort_order ASC",
            db_alias=DB,
        )

        tree = []
        lookup = {}
        for r in regions:
            r["value"] = r["id"]
            r["children"] = []
            lookup[r["id"]] = r

        for r in regions:
            pid = r["pid"]
            if pid == 0:
                tree.append(r)
            else:
                if pid in lookup:
                    lookup[pid]["children"].append(r)

        def clean_empty_children(nodes):
            for n in nodes:
                if not n["children"]:
                    del n["children"]
                else:
                    clean_empty_children(n["children"])

        clean_empty_children(tree)

        result = {"code": 0, "data": tree}
        cache.set(cache_key, result, CACHE_TIMEOUT)
        return JsonResponse(result)
    except Exception as e:
        logger.error(f"获取级联树失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@csrf_exempt
@require_http_methods(["POST"])
def save_api(request):
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    rid = data.get("id")
    pid = data.get("pid")
    code = data.get("code", "").strip()
    level = data.get("level")
    short_name = data.get("short_name", "").strip()
    full_name = data.get("full_name", "").strip()
    sort_order = data.get("sort_order", 0)
    is_active = 1 if data.get("is_active") else 0

    # 新增的扩展字段
    old_name = data.get("old_name") or ""
    old_full_name = data.get("old_full_name") or ""
    history = data.get("history") or ""
    resident_pop = data.get("resident_pop") or 0
    resident_household = data.get("resident_household") or 0
    male_pop = data.get("male_pop") or 0
    female_pop = data.get("female_pop") or 0
    remark = data.get("remark") or ""

    if not short_name or not full_name:
        return JsonResponse({"code": 400, "msg": "名称不能为空"})

    try:
        if rid:
            # 修改
            execute_sql(
                """
                UPDATE B_region 
                SET code=?, short_name=?, full_name=?, sort_order=?, is_active=?, 
                    old_name=?, old_full_name=?, history=?, 
                    resident_pop=?, resident_household=?, male_pop=?, female_pop=?, remark=? 
                WHERE id=?
                """,
                (
                    code,
                    short_name,
                    full_name,
                    sort_order,
                    is_active,
                    old_name,
                    old_full_name,
                    history,
                    resident_pop,
                    resident_household,
                    male_pop,
                    female_pop,
                    remark,
                    rid,
                ),
                db_alias=DB,
            )
        else:
            # 新增
            execute_sql(
                """
                INSERT INTO B_region (pid, code, level, short_name, full_name, sort_order, is_active, 
                                      old_name, old_full_name, history, resident_pop, resident_household, male_pop, female_pop, remark) 
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    code,
                    level,
                    short_name,
                    full_name,
                    sort_order,
                    is_active,
                    old_name,
                    old_full_name,
                    history,
                    resident_pop,
                    resident_household,
                    male_pop,
                    female_pop,
                    remark,
                ),
                db_alias=DB,
            )

        cache.delete("region:cascader_tree")
        cache.delete_pattern("stats:*")
        return JsonResponse({"code": 0, "msg": "保存成功"})
    except Exception as e:
        logger.error(f"保存区划失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
