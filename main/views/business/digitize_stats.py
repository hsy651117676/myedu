"""
档案数字化统计（分单位）
this: main/views/business/digitize_stats.py
html: templates/business/digitize_stats.html
mssql: DEPART, USERS_DEPARTMENT, RS_INFO, YW_INFO
route: /business/digitize-stats/, /business/api/digitize-tree/, /business/api/digitize-stats/
permission: @archive_user_required（页面）+ 各 API 内部校验（管理员全量，普通用户仅本单位）

========== 口径（2026-12-29 用户定稿）==========
数据源：YW_INFO（一人一条，RSID 关联），全部落在三个字段里，不改表结构。
    IsDigital  int          → 应扫页数（未登记为 NULL，统计按 0）
    ZB         varchar(50)  → 原始已扫页数（文本数字，TRY_CAST 转 int）
    FB         varchar(50)  → 高清已扫页数（文本数字，TRY_CAST 转 int）

    只统计三个绝对量：应扫 / 原始已扫 / 高清已扫，不做相加、不取大。
    原始完成率 = ZB / IsDigital * 100
    高清完成率 = FB / IsDigital * 100
    单位一律为「页」。
    十大类分类统计不属于本业务，只看单位总数，故不提供分类明细接口。

========== 为什么这么取数 ==========
早先按 RS_DESCRIPT_{rsid} 分表逐人 COUNT，千人级要扫上千张表，这是性能根因。
改用 YW_INFO 后一条 GROUP BY 出全部单位，与人数、材料数无关。
YW_INFO 以 RSID 唯一，内层先按 RSID 聚合，脏重复行不会放大页数。
"""

import logging

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from main.cache import redis_cache as cache
from main.utils import _get_conn
from main.utils.decorators import archive_user_required, _is_admin
from main.views.business.archive_stats_service import get_full_tree

logger = logging.getLogger(__name__)

CACHE_TTL = 600

# YW_INFO 一人一条；先按 RSID 聚合成一人一行的子集，避免脏重复行把页数翻倍
_YW_SUB = """
    SELECT RSID,
           MAX(IsDigital) AS IsDigital,
           MAX(TRY_CAST(ZB AS int)) AS ZB,
           MAX(TRY_CAST(FB AS int)) AS FB
    FROM YW_INFO
    GROUP BY RSID
"""


def _rate(part, total):
    return round(part / total * 100, 1) if total else 0


def _safe_tids(raw):
    out, seen = [], set()
    for piece in str(raw or "").split(","):
        piece = piece.strip()
        if not piece:
            continue
        try:
            tid = int(piece)
        except (ValueError, TypeError):
            continue
        if tid in seen:
            continue
        seen.add(tid)
        out.append(tid)
    return out


def _own_tids(request):
    if _is_admin(request):
        return None
    au = request.session.get("archive_user", {}) or {}
    try:
        own = int(au.get("depart_id", 0))
    except (ValueError, TypeError):
        own = 0
    return {own} if own else set()


def _tree_context():
    conn = _get_conn()
    try:
        cursor = conn.cursor()
        tree = get_full_tree(cursor)
        cursor.close()
    finally:
        conn.close()
    return tree


def _allowed_tids(request, tids):
    """选中组 → 展开成它下面全部子单位；非管理员只保留本单位"""
    tree = _tree_context()
    own = _own_tids(request)
    group_of, children_of = {}, {}
    for g in tree["groups"]:
        children_of[g["tid"]] = [c["tid"] for c in g["children"]]
        for c in g["children"]:
            group_of[c["tid"]] = g["tid"]

    expanded, seen = [], set()
    for tid in tids:
        for t in [tid] + children_of.get(tid, []):
            if t in seen:
                continue
            if own is not None and t not in own and group_of.get(t) not in own:
                continue
            seen.add(t)
            expanded.append(t)
    return expanded


def _dept_names(tids):
    if not tids:
        return {}
    try:
        conn = _get_conn()
        c = conn.cursor()
        ph = ",".join(["?"] * len(tids))
        c.execute(f"SELECT bm, BMMC FROM DEPART WHERE bm IN ({ph})", tids)
        names = {int(b): n for b, n in c.fetchall() if b is not None}
        c.close()
        conn.close()
        return names
    except Exception as e:
        logger.warning(f"取单位名失败: {e}")
        return {}


@login_required
@archive_user_required
def page(request):
    return render(request, "business/digitize_stats.html")


@login_required
@require_GET
def tree_api(request):
    tree = _tree_context()
    own = _own_tids(request)
    if own is not None:
        groups = []
        for g in tree["groups"]:
            kids = [c for c in g["children"] if c["tid"] in own]
            if g["tid"] in own:
                keep = {
                    "tid": g["tid"],
                    "tname": g["tname"],
                    "count": g["count"],
                    "children": g["children"],
                }
            elif kids:
                keep = {
                    "tid": g["tid"],
                    "tname": g["tname"],
                    "count": sum(c["count"] for c in kids),
                    "children": kids,
                }
            else:
                continue
            groups.append(keep)
        tree = {"groups": groups, "total": sum(g["count"] for g in groups)}
    return JsonResponse({"code": 0, **tree})


@login_required
@require_GET
def stats_api(request):
    """单位级汇总：一条 GROUP BY 出全部单位"""
    tids = _safe_tids(request.GET.get("tids", ""))
    if not tids:
        return JsonResponse({"code": 400, "msg": "请先选择单位"})
    tids = _allowed_tids(request, tids)
    if not tids:
        return JsonResponse({"code": 403, "msg": "无权访问所选单位"})

    cache_key = "digitize_stats:v4:" + ",".join(str(t) for t in sorted(tids))
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(cached)

    ph = ",".join(["?"] * len(tids))
    conn = _get_conn()
    try:
        c = conn.cursor()
        c.execute(
            f"""
            SELECT u.DEPARTMENTID,
                   COUNT(*) AS persons,
                   SUM(CASE WHEN w.IsDigital IS NOT NULL THEN 1 ELSE 0 END) AS registered,
                   SUM(ISNULL(w.IsDigital,0)) AS should,
                   SUM(ISNULL(w.ZB,0)) AS zb,
                   SUM(ISNULL(w.FB,0)) AS fb
            FROM USERS_DEPARTMENT u
            INNER JOIN RS_INFO r ON r.RSID = u.RSID
            LEFT JOIN ({_YW_SUB}) w ON w.RSID = u.RSID
            WHERE u.DEPARTMENTID IN ({ph})
            GROUP BY u.DEPARTMENTID
            """,
            tids,
        )
        by_dept = {}
        for dept, persons, registered, should, zb, fb in c.fetchall():
            by_dept[int(dept)] = {
                "persons": int(persons or 0),
                "registered": int(registered or 0),
                "should": int(should or 0),
                "zb": int(zb or 0),
                "fb": int(fb or 0),
            }
        c.close()
    finally:
        conn.close()

    names = _dept_names(tids)
    rows = []
    grand = {"persons": 0, "registered": 0, "should": 0, "zb": 0, "fb": 0}
    for tid in tids:
        d = by_dept.get(tid, {})
        should = d.get("should", 0)
        zb = d.get("zb", 0)
        fb = d.get("fb", 0)
        rows.append(
            {
                "tid": tid,
                "tname": names.get(tid, ""),
                "persons": d.get("persons", 0),
                "registered": d.get("registered", 0),
                "should": should,
                "zb": zb,
                "zb_rate": _rate(zb, should),
                "fb": fb,
                "fb_rate": _rate(fb, should),
            }
        )
        for k in grand:
            grand[k] += d.get(k, 0)

    grand["zb_rate"] = _rate(grand["zb"], grand["should"])
    grand["fb_rate"] = _rate(grand["fb"], grand["should"])

    payload = {"code": 0, "data": rows, "summary": grand}
    try:
        cache.set(cache_key, payload, CACHE_TTL)
    except Exception:
        pass
    return JsonResponse(payload)
