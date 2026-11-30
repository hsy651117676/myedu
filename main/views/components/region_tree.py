# -*- coding: utf-8 -*-
"""
this:myedu/main/views/components/region_tree.py

区域树与级联选择器组件视图（按需加载）
"""

import logging
from django.contrib.auth.decorators import login_required
from main.cache import redis_cache as cache
from django.core.serializers.json import DjangoJSONEncoder
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_http_methods

from main.utils import query_dict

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
    # 区分真实区划与补层容器：virtual = 市辖区/省直辖县级/自建代管等空壳节点
    r["node_type"] = r.get("node_type") or "normal"
    r["is_virtual"] = r["node_type"] == "virtual"
    return r


def _build_path_map(region_ids):
    """
    给一批 region_id 补完整 id 路径（省→市→县→镇→村）。
    一次向上回溯，最多 6 层（防环）。返回 {rid: [id...]}。
    """
    ids = []
    for i in region_ids:
        try:
            v = int(i)
            if v:
                ids.append(v)
        except (TypeError, ValueError):
            continue
    if not ids:
        return {}

    id_to_pid = {}
    frontier = set(ids)
    guard = 0
    while frontier and guard < 6:
        guard += 1
        ids_str = ",".join(map(str, frontier))
        rows = query_dict(
            f"SELECT id, pid FROM B_region WHERE id IN ({ids_str})",
            db_alias=DB,
        )
        next_frontier = set()
        for r in rows:
            rid = int(r["id"])
            pid = int(r["pid"] or 0)
            id_to_pid[rid] = pid
            if pid and pid not in id_to_pid:
                next_frontier.add(pid)
        frontier = next_frontier

    path_map = {}
    for rid in ids:
        chain = []
        cur = rid
        seen = set()
        while cur and cur not in seen:
            seen.add(cur)
            chain.append(cur)
            cur = id_to_pid.get(cur, 0)
        path_map[rid] = list(reversed(chain))
    return path_map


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
                   name_all, is_active, sort_order, node_type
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
            SELECT id, pid, level, short_name, name_all, full_name, code, is_active,
                   sort_order, node_type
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


@login_required
@require_http_methods(["GET"])
def region_search_api(request):
    """
    级联选择器的关键字搜索。

    Element Plus 的 el-cascader 开了 lazy 之后，自带 filterable 是失效的
    （它只能过滤已加载的节点，等于没过滤），所以搜索必须走服务端。

    只返回 4/5 级真实节点（人员归属只能是这两级），补层容器直接排除。
    排序按 name_all 长度：同名时短路径（层级浅）优先。
    """
    kw = (request.GET.get("q") or "").strip()
    if len(kw) < 2:
        return JsonResponse({"code": 0, "data": []})

    cache_key = f"components:region_search:{kw}"
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse(cached, encoder=DjangoJSONEncoder)

    # 直接拼接（pyodbc 传参在中文 LIKE 上有坑），只做最小转义
    kw_sql = kw.replace("'", "''")

    try:
        sql = f"""
            SELECT TOP 20 id, pid, level, short_name, full_name, code,
                   name_all, sort_order, node_type
            FROM B_region
            WHERE level IN (4, 5)
              AND (is_active = 1 OR is_active IS NULL)
              AND (node_type IS NULL OR node_type <> 'virtual')
              AND (
                    short_name LIKE N'%{kw_sql}%'
                 OR full_name  LIKE N'%{kw_sql}%'
                 OR name_all  LIKE N'%{kw_sql}%'
                 OR code  LIKE N'{kw_sql}%'
              )
            ORDER BY level ASC, LEN(name_all) ASC, sort_order ASC
        """
        rows = [_to_native(r) for r in query_dict(sql, db_alias=DB)]
        # 前端要显示完整路径，label 直接用 name_all
        for r in rows:
            r["pathLabel"] = r["name_all"] or r["short_name"]

        result = {"code": 0, "data": rows}
        cache.set(cache_key, result, 300)
        return JsonResponse(result, encoder=DjangoJSONEncoder)
    except Exception as e:
        logger.error("区划搜索失败 (q=%s): %s", kw, e, exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)}, encoder=DjangoJSONEncoder)


@login_required
@require_http_methods(["GET"])
def region_path_api(request):
    """
    传 id，返回完整 id 路径（省→...→自身）。级联组件 set-value-by-id 用。
    """
    raw = (request.GET.get("id") or "").strip()
    try:
        rid = int(raw)
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "id 非法"})

    cache_key = f"components:region_path:{rid}"
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse({"code": 0, "data": cached}, encoder=DjangoJSONEncoder)

    path_map = _build_path_map([rid])
    path = path_map.get(rid, [])
    if not path:
        return JsonResponse({"code": 404, "msg": "区划不存在"})

    cache.set(cache_key, path, 3600)
    return JsonResponse({"code": 0, "data": path}, encoder=DjangoJSONEncoder)
