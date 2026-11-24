# -*- coding: utf-8 -*-
"""
this:myedu/main/views/components/region_tree.py

区域树与级联选择器组件视图（按需加载）
"""

import logging
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.serializers.json import DjangoJSONEncoder
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_http_methods

from main.utils import query_dict
from django.core.cache import cache

logger = logging.getLogger(__name__)
DB = "POPULATION_DB"


def _to_native(r):
    r["id"] = int(r["id"])
    r["pid"] = int(r["pid"]) if r.get("pid") is not None else 0
    r["level"] = int(r["level"]) if r.get("level") is not None else 0
    r["is_active"] = bool(r["is_active"]) if r.get("is_active") is not None else True
    r["value"] = r["id"]
    r["name_all"] = r.get("name_all") or ""
    r["fullName"] = r["name_all"]
    r["short_name"] = r.get("short_name") or ""
    r["full_name"] = r.get("full_name") or ""
    r["code"] = r.get("code") or ""
    r["sort_order"] = r.get("sort_order") or 0
    r["label"] = r["short_name"]
    return r


@login_required
@xframe_options_sameorigin
def region_tree_page(request):
    return render(request, "components/region_tree_embed.html")


@login_required
@xframe_options_sameorigin
def region_cascade_page(request):
    return render(request, "components/region_cascade_embed.html")


@login_required
@xframe_options_sameorigin
def region_tree_manage_page(request):
    return render(request, "components/region_tree_manage_embed.html")


@login_required
@require_http_methods(["GET"])
def region_children_api(request):
    """
    懒加载子节点数据接口（Redis 缓存加持）。
    """
    pid = request.GET.get("pid")
    mode = request.GET.get("mode", "select")

    if pid is None or pid == "":
        pid = 0
    else:
        try:
            pid = int(pid)
        except ValueError:
            pid = 0

    # 区分管理端和业务端缓存：select 只缓存启用节点，manage 包含停用节点
    cache_key = f"components:region_children:{mode}:{pid}"

    # 1. 读缓存
    cached_data = cache.get(cache_key)
    if cached_data is not None:
        return JsonResponse({"code": 0, "data": cached_data}, encoder=DjangoJSONEncoder)

    try:
        # 2. 查库（直接 f-string 拼接绕过 pyodbc 参数兼容问题）
        sql = f"""
            SELECT id, pid, level, short_name, full_name, code,
                   name_all, is_active, sort_order
            FROM B_region
            WHERE pid = {pid}
        """
        if mode != "manage":
            sql += " AND (is_active = 1 OR is_active IS NULL)"
        sql += " ORDER BY sort_order ASC, id ASC"

        regions = query_dict(sql, db_alias=DB)
        data = [_to_native(r) for r in regions]

        # 计算 isLeaf
        if data:
            ids = [r["id"] for r in data]
            ids_str = ",".join(map(str, ids))
            child_sql = f"""
                SELECT pid, COUNT(1) as cnt 
                FROM B_region 
                WHERE pid IN ({ids_str}) 
                GROUP BY pid
            """
            child_counts = query_dict(child_sql, db_alias=DB)
            count_map = {r["pid"]: r["cnt"] for r in child_counts}

            for r in data:
                r["isLeaf"] = count_map.get(r["id"], 0) == 0

        # 3. 写缓存（默认 300s 过期，与 settings.TIMEOUT 一致）
        cache.set(cache_key, data, timeout=300)

        return JsonResponse({"code": 0, "data": data}, encoder=DjangoJSONEncoder)

    except Exception as e:
        logger.error("获取懒加载区划子节点失败 (pid=%s): %s", pid, e, exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)}, encoder=DjangoJSONEncoder)


@login_required
@require_http_methods(["GET"])
def region_tree_api(request):
    """兼容旧版：全量树接口。"""
    CASCADER_CACHE_KEY = "components:region_tree:cascader_full"
    cached = cache.get(CASCADER_CACHE_KEY)
    if cached:
        return JsonResponse(cached, encoder=DjangoJSONEncoder)

    try:
        regions = query_dict(
            """
            SELECT id, pid, level, short_name, name_all, full_name, code, is_active, sort_order
            FROM B_region
            WHERE is_active = 1 OR is_active IS NULL
            ORDER BY sort_order ASC, id ASC
            """,
            db_alias=DB,
        )
        regions = [_to_native(r) for r in regions]

        lookup = {}
        for r in regions:
            r["children"] = []
            lookup[r["id"]] = r

        tree = []
        for r in regions:
            p = r.get("pid") or 0
            if p == 0:
                tree.append(r)
            elif p in lookup:
                lookup[p]["children"].append(r)

        def clear_empty(nodes):
            for n in nodes:
                if not n.get("children"):
                    n.pop("children", None)
                else:
                    clear_empty(n["children"])

        clear_empty(tree)
        result = {"code": 0, "data": tree}
        cache.set(CASCADER_CACHE_KEY, result, 60)
        return JsonResponse(result, encoder=DjangoJSONEncoder)

    except Exception as e:
        logger.error("获取全量区域树失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)}, encoder=DjangoJSONEncoder)
