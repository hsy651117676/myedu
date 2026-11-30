# -*- coding: utf-8 -*-
"""
this:myedu/main/views/population/region_manage.
行政区划管理视图

功能：提供 省-市-县-乡镇-村居 的树形结构查询、节点新增/修改/停用（软删除），
      以及供人员表单使用的级联下拉树接口。

本次修订要点：
1. name_all（全路径名）在新增和改名时自动维护，改名时级联刷新所有子孙节点；
2. 建树时孤儿节点（pid 指向不存在或已删除的节点）不再被静默丢弃，降级为根节点并告警；
3. 数值字段区分 NULL（未采集）与 0，避免"只改简称却把人口数写成 0"；
4. 所有入参做类型兜底，前端传 null / 空串不再导致 SQL 报错；
5. cache.delete_pattern 做能力探测，非 django-redis 后端不会让保存接口 500；
6. 新增节点改用 Django 托管连接 + OUTPUT INSERTED.id，避免手动 commit 与
   ATOMIC_REQUESTS 冲突，也避免 SCOPE_IDENTITY() 跨语句取错值；
7. 管理页树接口加 60s 短缓存，保存后失效。
"""

import json
import logging

from django.contrib.auth.decorators import login_required
from main.cache import redis_cache as cache
from django.db import connections
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from main.utils import query_dict, execute_sql

logger = logging.getLogger(__name__)

DB = "POPULATION_DB"

CACHE_TIMEOUT = 600
TREE_CACHE_TIMEOUT = 60
CASCADER_CACHE_KEY = "region:cascader_tree"
TREE_CACHE_KEY = "region:manage_tree"

MAX_LEVEL = 5

# 区划表参与读写的所有字段（前端表单 + 树展示）
TREE_FIELDS = """
    id, pid, code, level, short_name, full_name, name_all,
    old_name, old_full_name, history,
    resident_pop, resident_household, male_pop, female_pop,
    remark, is_active, sort_order, node_type
"""


# --------------------------------------------------------------------------
# 工具函数
# --------------------------------------------------------------------------


def _to_int(value, default=0):
    """普通整数兜底：None / '' / 非法值 -> default。"""
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_int_or_none(value):
    """
    统计类字段专用：保留 NULL 语义。
    None / '' -> None（表示"未采集"），非法值也按未采集处理。
    """
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _build_tree(regions):
    """
    把扁平的区划列表构建成树。

    与旧实现的区别：父节点不在结果集里时（例如根节点 pid 为 NULL、
    或父节点被物理删除），不再静默丢弃该节点，而是当作根节点处理并告警。
    """
    lookup = {}
    for r in regions:
        r["is_active"] = (
            bool(r["is_active"]) if r.get("is_active") is not None else True
        )
        r["children"] = []
        lookup[r["id"]] = r

    tree = []
    for r in regions:
        pid = r.get("pid") or 0
        if pid == 0:
            tree.append(r)
        elif pid in lookup:
            lookup[pid]["children"].append(r)
        else:
            logger.warning(
                "区划节点 %s(id=%s) 的父节点 pid=%s 不存在，已作为根节点处理",
                r.get("short_name"),
                r.get("id"),
                pid,
            )
            tree.append(r)
    return tree


def _clear_empty_children(nodes):
    """级联下拉树不需要空的 children 键，否则 Element Plus 会显示可展开箭头。"""
    for n in nodes:
        if not n.get("children"):
            n.pop("children", None)
        else:
            _clear_empty_children(n["children"])


def _invalidate_cache():
    """
    清理区划相关缓存。delete_pattern 仅 django-redis 支持，做能力探测。

    注意：树组件（/components/region-children-api/）是按 pid 分片缓存的，
    key 形如 components:region_children:{mode}:{pid}，若不在这里清掉，
    新增/改名/停用后前端刷新节点仍会读到旧数据，最长 300 秒看不到变化。
    """
    cache.delete(CASCADER_CACHE_KEY)
    cache.delete(TREE_CACHE_KEY)
    try:
        cache.delete_pattern("stats:*")
        cache.delete_pattern("components:region_children:*")
        cache.delete("components:region_tree:cascader_full")
    except AttributeError:
        logger.warning("当前缓存后端不支持 delete_pattern，已跳过 stats:* 清理")
    except Exception as e:  # noqa: BLE001
        logger.warning("清理 stats:* 缓存失败（不影响保存结果）: %s", e)


def _build_name_all(pid, node_name):
    """
    根据父节点全路径拼接当前节点全路径。

    口径：全路径统一用“全称”（full_name）拼接，与库内存量数据一致
    （如 贵州省/六盘水市/盘州市/淤泥彝族乡/岩博村民委员会）。
    早期实现用的是简称，会导致改一次节点就把 path 降级成简称。
    """
    parent_path = ""
    if pid:
        prow = query_dict(
            "SELECT name_all, short_name FROM B_region WHERE id=?",
            (pid,),
            db_alias=DB,
        )
        if prow:
            parent_path = (
                prow[0].get("name_all") or prow[0].get("short_name") or ""
            ).strip()
    return f"{parent_path}/{node_name}" if parent_path else node_name


def _refresh_name_all_subtree(rid, root_path):
    """
    以 rid 为根，递归刷新其自身及所有子孙的 name_all。
    SQL Server 递归 CTE。
    """
    sql = """
        SET NOCOUNT ON;
        WITH T AS (
            SELECT id, CAST(? AS NVARCHAR(900)) AS path
            FROM B_region WHERE id = ?
            UNION ALL
            SELECT r.id, CAST(T.path + N'/' + r.full_name AS NVARCHAR(900))
            FROM B_region r INNER JOIN T ON r.pid = T.id
        )
        UPDATE r SET r.name_all = T.path
        FROM B_region r INNER JOIN T ON r.id = T.id
        OPTION (MAXRECURSION 0);
    """
    execute_sql(sql, (root_path, rid), db_alias=DB)


# --------------------------------------------------------------------------
# 页面
# --------------------------------------------------------------------------


@login_required
def page(request):
    return render(request, "population/region_manage.html")


# --------------------------------------------------------------------------
# 树接口（管理页用，返回全部字段，含停用节点）
# --------------------------------------------------------------------------


@login_required
def tree_api(request):
    """
    默认返回整棵树（兼容旧前端）；
    传 pid 时只返回该节点及其直接下级，供懒加载使用，
    避免一次性把 7.9 万节点（含 history 长文本）塞进一个 JSON。
    """
    pid_param = request.GET.get("pid")
    pid = _to_int(pid_param, 0) if pid_param not in (None, "") else None

    cache_key = TREE_CACHE_KEY if pid is None else f"{TREE_CACHE_KEY}:{pid}"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(cached)

    try:
        if pid is None:
            sql = f"SELECT {TREE_FIELDS} FROM B_region ORDER BY sort_order ASC, id ASC"
            params = ()
        else:
            sql = (
                f"SELECT {TREE_FIELDS} FROM B_region "
                "WHERE id = ? OR pid = ? ORDER BY sort_order ASC, id ASC"
            )
            params = (pid, pid)
        regions = query_dict(sql, params, db_alias=DB)
        tree = _build_tree(regions)
        result = {"code": 0, "data": tree}
        cache.set(cache_key, result, TREE_CACHE_TIMEOUT)
        return JsonResponse(result)
    except Exception as e:  # noqa: BLE001
        logger.error("获取区划树失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})


# --------------------------------------------------------------------------
# 级联下拉接口（人员表单用，只返回启用节点）
# --------------------------------------------------------------------------


@login_required
def cascader_api(request):
    cached = cache.get(CASCADER_CACHE_KEY)
    if cached:
        return JsonResponse(cached)

    try:
        regions = query_dict(
            """
            SELECT id, pid, level, short_name AS label
            FROM B_region
            WHERE is_active = 1 OR is_active IS NULL
            ORDER BY sort_order ASC, id ASC
            """,
            db_alias=DB,
        )
        for r in regions:
            r["value"] = r["id"]

        tree = _build_tree(regions)
        _clear_empty_children(tree)

        result = {"code": 0, "data": tree}
        cache.set(CASCADER_CACHE_KEY, result, CACHE_TIMEOUT)
        return JsonResponse(result)
    except Exception as e:  # noqa: BLE001
        logger.error("获取级联树失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})


# --------------------------------------------------------------------------
# 保存（新增 / 修改）
# --------------------------------------------------------------------------


@login_required
@csrf_exempt
@require_http_methods(["POST"])
def save_api(request):
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"code": 400, "msg": "参数格式错误"})
    if not isinstance(data, dict):
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    rid = _to_int(data.get("id"), 0) or None
    pid = _to_int(data.get("pid"), 0)
    level = _to_int(data.get("level"), 0)
    sort_order = _to_int(data.get("sort_order"), 0)
    is_active = 1 if data.get("is_active") else 0

    code = (data.get("code") or "").strip()
    short_name = (data.get("short_name") or "").strip()
    full_name = (data.get("full_name") or "").strip()

    old_name = (data.get("old_name") or "").strip()
    old_full_name = (data.get("old_full_name") or "").strip()
    history = data.get("history") or ""
    remark = data.get("remark") or ""

    # 统计字段：保留 NULL（未采集）语义，不要一律落成 0
    resident_pop = _to_int_or_none(data.get("resident_pop"))
    resident_household = _to_int_or_none(data.get("resident_household"))
    male_pop = _to_int_or_none(data.get("male_pop"))
    female_pop = _to_int_or_none(data.get("female_pop"))

    if not short_name or not full_name:
        return JsonResponse({"code": 400, "msg": "简称和全称不能为空"})
    if not (1 <= level <= MAX_LEVEL):
        return JsonResponse({"code": 400, "msg": f"层级必须在 1-{MAX_LEVEL} 之间"})

    try:
        # ---- 层级校验：level 必须等于父级 level + 1 ----
        if pid:
            parent = query_dict(
                "SELECT id, level, name_all, short_name FROM B_region WHERE id=?",
                (pid,),
                db_alias=DB,
            )
            if not parent:
                return JsonResponse({"code": 400, "msg": "上级节点不存在"})
            plevel = _to_int(parent[0]["level"])
            # 常规：子级 = 父级 + 1
            # 例外：不设县级的地市直管乡镇（东莞/中山/儋州/嘉峪关共 94 条），
            #       level 4 允许直接挂在 level 2 的市下面。
            if level != plevel + 1 and not (plevel == 2 and level == 4):
                return JsonResponse({"code": 400, "msg": "层级与上级节点不匹配"})
            if parent[0]["level"] >= MAX_LEVEL:
                return JsonResponse(
                    {"code": 400, "msg": f"已达最大层级 {MAX_LEVEL}，不能再添加子节点"}
                )
        else:
            if level != 1:
                return JsonResponse({"code": 400, "msg": "顶级节点层级必须为 1"})

        # ---- 环校验：修改时 pid 不能是自身的子孙 ----
        if rid and pid:
            cur, visited = pid, set()
            while cur and cur not in visited:
                visited.add(cur)
                if cur == rid:
                    return JsonResponse(
                        {"code": 400, "msg": "上级节点不能是自己或自己的子孙"}
                    )
                p = query_dict(
                    "SELECT pid FROM B_region WHERE id=?", (cur,), db_alias=DB
                )
                cur = _to_int(p[0]["pid"], 0) if p else 0

        # ---- 区划代码唯一 ----
        if code:
            exists = query_dict(
                "SELECT id FROM B_region WHERE code=? AND id!=?",
                (code, rid or 0),
                db_alias=DB,
            )
            if exists:
                return JsonResponse({"code": 400, "msg": "区划代码已存在"})

        # ---- 同父节点下简称不重复 ----
        dup = query_dict(
            "SELECT id FROM B_region WHERE pid=? AND short_name=? AND id!=?",
            (pid, short_name, rid or 0),
            db_alias=DB,
        )
        if dup:
            return JsonResponse({"code": 400, "msg": "同一上级下已存在同名节点"})

        name_all = _build_name_all(pid, full_name)

        if rid:
            # ============ 修改 ============
            before = query_dict(
                "SELECT short_name, name_all, pid FROM B_region WHERE id=?",
                (rid,),
                db_alias=DB,
            )
            if not before:
                return JsonResponse({"code": 400, "msg": "节点不存在或已被删除"})

            execute_sql(
                """
                UPDATE B_region
                SET code=?, short_name=?, full_name=?, name_all=?, sort_order=?, is_active=?,
                    old_name=?, old_full_name=?, history=?,
                    resident_pop=?, resident_household=?, male_pop=?, female_pop=?, remark=?
                WHERE id=?
                """,
                (
                    code,
                    short_name,
                    full_name,
                    name_all,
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

            # 全路径变化时，级联刷新所有子孙
            if (before[0].get("name_all") or "") != name_all:
                try:
                    _refresh_name_all_subtree(rid, name_all)
                except Exception as e:  # noqa: BLE001
                    # 子孙刷新失败不应让整个保存失败，记录后由回填脚本兜底
                    logger.error(
                        "级联刷新 name_all 失败(id=%s): %s", rid, e, exc_info=True
                    )

            new_id = rid
        else:
            # ============ 新增 ============
            new_id = _insert_region(
                pid=pid,
                code=code,
                level=level,
                short_name=short_name,
                full_name=full_name,
                name_all=name_all,
                sort_order=sort_order,
                is_active=is_active,
                old_name=old_name,
                old_full_name=old_full_name,
                history=history,
                resident_pop=resident_pop,
                resident_household=resident_household,
                male_pop=male_pop,
                female_pop=female_pop,
                remark=remark,
            )

        _invalidate_cache()
        return JsonResponse(
            {"code": 0, "msg": "保存成功", "id": new_id, "name_all": name_all}
        )
    except Exception as e:  # noqa: BLE001
        logger.error("保存区划失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": f"保存失败: {e}"})


def _insert_region(**f):
    """
    插入区划节点并返回自增 id。

    使用 Django 托管连接，避免手动 commit 与 ATOMIC_REQUESTS 冲突；
    用 OUTPUT INSERTED.id 一次性取回主键，避免 SCOPE_IDENTITY() 分两条语句执行时取错值。
    """
    columns = (
        "pid, code, level, short_name, full_name, name_all, sort_order, is_active, "
        "old_name, old_full_name, history, resident_pop, resident_household, "
        "male_pop, female_pop, remark"
    )
    params = (
        f["pid"],
        f["code"],
        f["level"],
        f["short_name"],
        f["full_name"],
        f["name_all"],
        f["sort_order"],
        f["is_active"],
        f["old_name"],
        f["old_full_name"],
        f["history"],
        f["resident_pop"],
        f["resident_household"],
        f["male_pop"],
        f["female_pop"],
        f["remark"],
    )

    conn = connections[DB]
    with conn.cursor() as cursor:
        cursor.execute(
            f"SET NOCOUNT ON; INSERT INTO B_region ({columns}) OUTPUT INSERTED.id VALUES ({','.join(['?'] * len(params))})",
            params,
        )
        row = cursor.fetchone()
        if row and row[0] is not None:
            return int(row[0])

    # 兜底：驱动不支持 OUTPUT 返回值时，按全路径反查
    back = query_dict(
        "SELECT TOP 1 id FROM B_region WHERE name_all=? ORDER BY id DESC",
        (f["name_all"],),
        db_alias=DB,
    )
    return int(back[0]["id"]) if back else None


# --------------------------------------------------------------------------
# 停用（软删除）
# --------------------------------------------------------------------------


@login_required
@csrf_exempt
@require_http_methods(["POST"])
def delete_api(request):
    """
    软删除：仅把节点及其所有子孙置为停用，不物理删除。

    区划数据通常已被人员、统计等业务表引用，物理删除会留下悬挂外键，
    因此这里统一走 is_active=0；同时级联停用它的所有子孙节点。
    """
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    rid = _to_int(data.get("id"), 0)
    if not rid:
        return JsonResponse({"code": 400, "msg": "缺少节点 id"})

    try:
        row = query_dict(
            "SELECT id, short_name FROM B_region WHERE id=?", (rid,), db_alias=DB
        )
        if not row:
            return JsonResponse({"code": 400, "msg": "节点不存在"})

        # 级联停用自身及所有子孙
        execute_sql(
            """
            SET NOCOUNT ON;
            WITH T AS (
                SELECT id FROM B_region WHERE id = ?
                UNION ALL
                SELECT r.id FROM B_region r INNER JOIN T ON r.pid = T.id
            )
            UPDATE r SET r.is_active = 0
            FROM B_region r INNER JOIN T ON r.id = T.id
            OPTION (MAXRECURSION 0);
            """,
            (rid,),
            db_alias=DB,
        )

        _invalidate_cache()
        return JsonResponse(
            {"code": 0, "msg": f"已停用「{row[0]['short_name']}」及其下级节点"}
        )
    except Exception as e:  # noqa: BLE001
        logger.error("停用区划失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})


# --------------------------------------------------------------------------
# name_all 全量回填（一次性运维接口，建议仅管理员可访问）
# --------------------------------------------------------------------------


@login_required
@csrf_exempt
@require_http_methods(["POST"])
def rebuild_name_all_api(request):
    """按 short_name 递归重算全表 name_all，用于修复历史脏数据。"""
    try:
        execute_sql(
            """
            SET NOCOUNT ON;
            WITH T AS (
                SELECT id, CAST(full_name AS NVARCHAR(900)) AS path
                FROM B_region
                WHERE pid = 0 OR pid IS NULL OR pid NOT IN (SELECT id FROM B_region)
                UNION ALL
                SELECT r.id, CAST(T.path + N'/' + r.full_name AS NVARCHAR(900))
                FROM B_region r INNER JOIN T ON r.pid = T.id
            )
            UPDATE r SET r.name_all = T.path
            FROM B_region r INNER JOIN T ON r.id = T.id
            OPTION (MAXRECURSION 0);
            """,
            db_alias=DB,
        )
        _invalidate_cache()
        return JsonResponse({"code": 0, "msg": "name_all 全量重建完成"})
    except Exception as e:  # noqa: BLE001
        logger.error("重建 name_all 失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})
