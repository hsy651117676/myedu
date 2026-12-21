"""
党组会上会情况统计 —— 接口
this: main/views/business/meeting_stats.py
html: templates/business/meeting_stats.html, templates/business/meeting_stats_js.html
mssql: z_meeting, z_meeting_batch, RS_INFO, USERS_DEPARTMENT, DEPART
route: /business/meeting-stats/, /business/api/meeting-stats/*
permission: @archive_user_required（档案用户）
note:
- 复用 archive_stats_service 的 get_full_tree / get_unit_stats
- 统计口径见 meeting_stats_service.py 头注释
- 下钻"记录明细"全部展示（有效/作废/待上会）
- 下钻展示：具体单位（末级部门）、联系电话等常用信息，不含身份证号
- 导出：完整信息，含身份证号
- 导出记录表由 fetch_record_rows 一条 JOIN 直出，不再依赖人员字典里的 RECORDS 键
- build_meeting_filter_sql 遇到对不上的维度名会抛 ValueError，接口回 400（不能不加过滤当成"全部"）
"""

import json
import time
import hashlib
import logging
from urllib.parse import quote
from datetime import datetime

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from main.cache import redis_cache as cache

from main.utils.decorators import archive_user_required
from main.utils import _get_conn
from main.utils.retire_utils import clean_tids

from main.views.business.archive_stats_service import (
    get_full_tree,
    get_unit_stats,
)
from main.views.business.meeting_stats_service import (
    get_meeting_dimensions_stats,
    build_meeting_filter_sql,
    build_detail_records,
    fetch_unit_names,
    fetch_record_rows,
    decorate_details,
    detail_select_sql,
    fill_derived,
)
from main.views.business.meeting_stats_excel import (
    generate_summary_excel,
    generate_detail_excel,
)

logger = logging.getLogger(__name__)


@login_required
@archive_user_required
def page(request):
    return render(request, "business/meeting_stats.html")


def _resolve_unit_tids(cursor, tids):
    """
    统一单位口径，四个入口（统计 / 钻取 / 汇总导出 / 明细导出）共用。

    一、这里绝不能挂 @login_required / @archive_user_required。
        这两个装饰器的第一个参数是 request，包装后会去取 request.user；
        本函数第一个参数是 cursor，于是报
        'pyodbc.Cursor' object has no attribute 'user' —— 之前钻取空页就是这个错。
        （get_full_tree(cursor) 只吃 cursor，不碰 request，与它无关。）

    二、没勾任何单位 = 全部。
        全部 = USERS_DEPARTMENT 里出现过的所有 DEPARTMENTID，不做任何业务过滤：
        人员挂在哪个部门就统计哪个部门，根节点、子单位一视同仁。

    三、勾的是"组"节点（DEPART 里 PID = -1 的根）时，把子单位一并展开，
        同时保留根节点本身 —— 万一有人直接挂在根部门上，也不会被漏掉。
        展开规则对齐 archive_stats_service.get_unit_stats 第 56~66 行。
    """
    tids = clean_tids(tids)
    try:
        if not tids:
            cursor.execute("SELECT DISTINCT DEPARTMENTID FROM USERS_DEPARTMENT")
            return clean_tids([r[0] for r in cursor.fetchall()])

        placeholders = ",".join(["?"] * len(tids))
        cursor.execute(
            f"SELECT bm FROM DEPART WHERE bm IN ({placeholders}) AND PID = -1", tids
        )
        group_tids = [r[0] for r in cursor.fetchall()]
        if not group_tids:
            return tids

        gph = ",".join(["?"] * len(group_tids))
        cursor.execute(f"SELECT bm FROM DEPART WHERE PID IN ({gph})", group_tids)
        children = [r[0] for r in cursor.fetchall()]

        # 根节点本身也保留：有人员直接挂根部门时不能漏
        return clean_tids(list(tids) + children) or tids
    except Exception:
        logger.exception("解析单位范围失败")
        return tids


def stats_api(request):
    cache_key = "meeting_stats_full_tree"
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse(cached)

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        tree_data = get_full_tree(cursor)
        result = {"code": 0, **tree_data}
        cursor.close()
        cache.set(cache_key, result, 3600)
        return JsonResponse(result)
    except Exception as e:
        logger.error(f"meeting_stats stats_api error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


@csrf_exempt
@login_required
@archive_user_required
def checked_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
        tids = data.get("tids", [])
    except Exception:
        return JsonResponse({"code": 400})

    tids = clean_tids(tids)
    empty_result = {
        "code": 0,
        "summary": {
            "总人数": 0,
            "已上会": 0,
            "未上会": 0,
            "上会率": 0,
            "上过1次": 0,
            "上过多次": 0,
            "待上会": 0,
            "没上过会": 0,
        },
        "status": [],
        "sub_status": [],
        "count": [],
        "type": [],
        "batch": [],
    }
    if not tids:
        # 没勾单位不等于没数据：先按整棵树兜底，兜底也空才算真空
        try:
            conn = _get_conn()
            cursor = conn.cursor()
            tids = _resolve_unit_tids(cursor, tids)
            cursor.close()
        except Exception as e:
            logger.warning(f"meeting_stats checked_api 全树兜底失败: {e}")
        if not tids:
            return JsonResponse(empty_result)

    sorted_tids = ",".join(sorted(tids))
    tids_hash = hashlib.md5(sorted_tids.encode("utf-8")).hexdigest()
    cache_key = f"meeting_stats_checked:{tids_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse(cached)

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        rows = get_unit_stats(cursor, tids)
        # 父节点没有子单位时 get_unit_stats 可能给空列表，这不等于没人
        unit_tids = [r["tid"] for r in rows] or clean_tids(tids)
        if not unit_tids:
            cursor.close()
            return JsonResponse(empty_result)
        result = get_meeting_dimensions_stats(cursor, unit_tids)
        result["code"] = 0
        cursor.close()
        cache.set(cache_key, result, 300)
        return JsonResponse(result)
    except Exception as e:
        logger.error(f"meeting_stats checked_api error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


@csrf_exempt
@login_required
@archive_user_required
def detail_by_range_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
        tids = data.get("tids", [])
        stat_type = data.get("type", "status")
        range_name = data.get("range", "")
        page = int(data.get("page", 1))
        page_size = int(data.get("page_size", 30))
    except Exception:
        return JsonResponse({"code": 400})

    tids = clean_tids(tids)

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        # 左侧没勾单位时按整棵树兜底，否则双击统计有数、一钻取就空
        tids = _resolve_unit_tids(cursor, tids)
        if not tids:
            cursor.close()
            return JsonResponse({"code": 0, "total": 0, "data": []})
        rows = get_unit_stats(cursor, tids)
        unit_tids = [r["tid"] for r in rows] or clean_tids(tids)
        if not unit_tids:
            cursor.close()
            return JsonResponse({"code": 0, "total": 0, "data": []})
        placeholders = ",".join(["?"] * len(unit_tids))

        try:
            where, params = build_meeting_filter_sql(stat_type, range_name, unit_tids)
        except ValueError as e:
            # 维度名对不上时宁可报错，也不能不加过滤把"全部人"当成这一类
            cursor.close()
            logger.warning(f"meeting_stats detail_by_range bad range: {e}")
            return JsonResponse({"code": 400, "msg": str(e)})

        # 用 RSID IN (子查询) 而不是 JOIN + DISTINCT：
        # 一个人可能在 USERS_DEPARTMENT 里有多行（职务明细），JOIN 会放大，
        # 只能靠 DISTINCT 兜，而 DISTINCT 三十几列时要做一次宽行排序/哈希。
        # 改成 IN 半连接后结果集天然不重复，COUNT(*) 就行。
        cursor.execute(
            f"""
            SELECT COUNT(*)
            FROM RS_INFO r
            WHERE r.RSID IN (
                SELECT u.RSID FROM USERS_DEPARTMENT u
                WHERE u.DEPARTMENTID IN ({placeholders})
            ) {where}
            """,
            params,
        )
        total = cursor.fetchone()[0]

        extra = detail_select_sql(cursor)
        offset = (page - 1) * page_size
        cursor.execute(
            f"""
            SELECT r.RSID, r.XM, r.XB, r.CSNY, r.WORKTIME, r.RYBH, r.JOBUNIT{extra}
            FROM RS_INFO r
            WHERE r.RSID IN (
                SELECT u.RSID FROM USERS_DEPARTMENT u
                WHERE u.DEPARTMENTID IN ({placeholders})
            ) {where}
            ORDER BY r.XM
            OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
            """,
            params,
        )
        cols = [c[0] for c in cursor.description]
        page_persons = fill_derived([dict(zip(cols, r)) for r in cursor.fetchall()])

        rsids = [p["RSID"] for p in page_persons]
        records_map = build_detail_records(cursor, rsids)
        unit_map = fetch_unit_names(cursor, rsids)

        out = []
        for p in decorate_details(page_persons, records_map, unit_map):
            out.append(
                {
                    "rsid": p["RSID"],
                    "XM": p.get("XM", ""),
                    "XB": p.get("XB", ""),
                    "CSNY": p.get("CSNY", ""),
                    "MZ": p.get("MZ", ""),
                    # 页面不放身份证号，辨认靠联系电话 + 具体单位
                    "SFZH": p.get("SFZH", ""),
                    "JOINTIME": p.get("JOINTIME", ""),
                    "QUANRIZIXUELI": p.get("QUANRIZIXUELI", ""),
                    "QUANRIZIYUANXIAO": p.get("QUANRIZIYUANXIAO", ""),
                    "ZW": p.get("ZW", ""),
                    "HSJS": p.get("HSJS", ""),
                    "JG": p.get("JG", ""),
                    "ZZMM": p.get("ZZMM", ""),
                    "JRSJ": p.get("JRSJ", ""),
                    "WHCD": p.get("WHCD", ""),
                    "ZYZC": p.get("ZYZC", ""),
                    "AGE": p.get("AGE", ""),
                    "WORK_AGE": p.get("WORK_AGE", ""),
                    "WORKTIME": p.get("WORKTIME", ""),
                    "RYBH": p.get("RYBH", ""),
                    "JOBUNIT": p.get("JOBUNIT", ""),
                    "UNIT": p.get("UNIT", ""),
                    "status": p.get("STATUS", ""),
                    "valid_count": p.get("VALID_COUNT", 0),
                    "pending_count": p.get("PENDING_COUNT", 0),
                    "first_met": p.get("FIRST_MET", ""),
                    "last_met": p.get("LAST_MET", ""),
                    "records": p.get("RECORDS", []),
                }
            )

        cursor.close()
        return JsonResponse({"code": 0, "total": total, "data": out})
    except Exception as e:
        logger.exception(f"meeting_stats detail_by_range error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@archive_user_required
def export_api(request):
    tids_str = request.GET.get("tids", "")
    tids = [t for t in tids_str.split(",") if t]
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        # 没勾任何单位 = 全部，与页面、钻取同一口径
        tids = _resolve_unit_tids(cursor, tids)

        rows = get_unit_stats(cursor, tids) if tids else []
        unit_tids = [r["tid"] for r in rows]
        stats = get_meeting_dimensions_stats(cursor, unit_tids) if unit_tids else {}
        cursor.close()

        buf = generate_summary_excel(rows, stats)
        filename = f"党组会上会统计_{datetime.now().strftime('%Y%m%d')}.xlsx"
        resp = HttpResponse(
            buf.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
        return resp
    except Exception as e:
        logger.error(f"meeting_stats export_api error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@archive_user_required
def export_detail_api(request):
    tids_str = request.GET.get("tids", "")
    stat_type = request.GET.get("type", "")
    range_name = request.GET.get("range", "")
    tids = [t for t in tids_str.split(",") if t]
    # 两张表分开导：已上会场景下两张表内容高度重复，一起导等于把时间翻倍
    sheet = (request.GET.get("sheet") or "all").strip().lower()
    if sheet not in ("all", "person", "record"):
        return JsonResponse({"code": 400, "msg": "sheet 只能是 person / record / all"})
    want_person = sheet in ("all", "person")
    want_record = sheet in ("all", "record")

    # 分步计时：导出慢要能看出慢在哪一步，不靠猜
    steps = []
    t_start = time.perf_counter()
    t_step = t_start

    def _mark(name):
        nonlocal t_step
        now = time.perf_counter()
        steps.append(f"{name}={(now - t_step) * 1000:.0f}ms")
        t_step = now

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        # 没勾单位 = 全部，与页面、钻取、汇总导出同一口径
        tids = _resolve_unit_tids(cursor, tids)
        rows = get_unit_stats(cursor, tids) if tids else []
        unit_tids = [r["tid"] for r in rows]
        placeholders = ",".join(["?"] * len(unit_tids))
        _mark("单位")

        where, params = "", list(unit_tids)
        if stat_type and range_name:
            try:
                where, params = build_meeting_filter_sql(
                    stat_type, range_name, unit_tids
                )
            except ValueError as e:
                cursor.close()
                logger.warning(f"meeting_stats export_detail bad range: {e}")
                return JsonResponse({"code": 400, "msg": str(e)})

        persons = []
        if unit_tids and want_person:
            extra = detail_select_sql(cursor)
            cursor.execute(
                f"""
                SELECT r.RSID, r.XM, r.XB, r.CSNY, r.WORKTIME, r.RYBH, r.JOBUNIT{extra}
                FROM RS_INFO r
                WHERE r.RSID IN (
                    SELECT u.RSID FROM USERS_DEPARTMENT u
                    WHERE u.DEPARTMENTID IN ({placeholders})
                ) {where}
                ORDER BY r.XM
                """,
                params,
            )
            cols = [c[0] for c in cursor.description]
            persons = fill_derived([dict(zip(cols, r)) for r in cursor.fetchall()])
            _mark(f"人员{len(persons)}人")
            rsids = [p["RSID"] for p in persons]
            records_map = build_detail_records(cursor, rsids)
            _mark("上会轨迹")
            unit_map = fetch_unit_names(cursor, rsids)
            # 导出保留完整身份证号，不做脱敏
            persons = decorate_details(persons, records_map, unit_map)
            _mark("单位名")

        # 记录表单独查一次：一条 JOIN 直接摊平，不再从 persons 的 RECORDS 键反推，
        # 所以"人员明细有人、上会记录明细却一条没有"这种情况不会再出现。
        record_rows = []
        if unit_tids and want_record:
            record_rows = fetch_record_rows(cursor, unit_tids, stat_type, range_name)
            _mark(f"记录{len(record_rows)}行")
        cursor.close()

        buf = generate_detail_excel(persons, record_rows, sheet=sheet)
        _mark("写Excel")
        logger.info(
            "meeting_stats export-detail 耗时 总=%.0fms | %s",
            (time.perf_counter() - t_start) * 1000,
            " ".join(steps),
        )
        filename = f"党组会上会人员_{datetime.now().strftime('%Y%m%d')}.xlsx"
        resp = HttpResponse(
            buf.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
        return resp
    except Exception as e:
        logger.error(f"meeting_stats export_detail_api error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
