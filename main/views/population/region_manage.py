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
from main.utils import query_dict, execute_sql, _get_conn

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
    pid = data.get("pid") or 0
    code = (data.get("code") or "").strip()
    level = data.get("level")
    short_name = (data.get("short_name") or "").strip()
    full_name = (data.get("full_name") or "").strip()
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
        # 层级校验：pid 必须存在，且 level 必须为父级 level + 1
        if pid:
            parent = query_dict(
                "SELECT level FROM B_region WHERE id=?", (pid,), db_alias=DB
            )
            if not parent:
                return JsonResponse({"code": 400, "msg": "上级节点不存在"})
            if level != parent[0]["level"] + 1:
                return JsonResponse({"code": 400, "msg": "层级与上级节点不匹配"})
        else:
            if level != 1:
                return JsonResponse({"code": 400, "msg": "顶级节点层级必须为1"})

        # 循环校验（修改时，pid 不能是 rid 的子孙）
        if rid and pid:
            cur, visited = pid, set()
            while cur and cur not in visited:
                visited.add(cur)
                if cur == rid:
                    return JsonResponse(
                        {"code": 400, "msg": "上级节点不能是自己的子孙"}
                    )
                p = query_dict(
                    "SELECT pid FROM B_region WHERE id=?", (cur,), db_alias=DB
                )
                cur = p[0]["pid"] if p else 0

        # 区划代码唯一
        if code:
            exists = query_dict(
                "SELECT id FROM B_region WHERE code=? AND id!=?",
                (code, rid or 0),
                db_alias=DB,
            )
            if exists:
                return JsonResponse({"code": 400, "msg": "区划代码已存在"})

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
            new_id = rid
        else:
            # 新增，需取回自增 id 返回给前端
            conn = _get_conn(DB)
            cursor = conn.cursor()
            try:
                cursor.execute(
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
                )
                cursor.execute("SELECT SCOPE_IDENTITY() AS id")
                row = cursor.fetchone()
                new_id = int(row[0]) if row and row[0] is not None else None
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                try:
                    cursor.close()
                except Exception:
                    pass

        cache.delete("region:cascader_tree")
        cache.delete_pattern("stats:*")
        return JsonResponse({"code": 0, "msg": "保存成功", "id": new_id})
    except Exception as e:
        logger.error(f"保存区划失败: {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})
