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
"""

import json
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


@login_required
@archive_user_required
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
        if not rows:
            cursor.close()
            return JsonResponse(empty_result)

        unit_tids = [r["tid"] for r in rows]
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
    if not tids:
        return JsonResponse({"code": 0, "total": 0, "data": []})

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        rows = get_unit_stats(cursor, tids)
        if not rows:
            cursor.close()
            return JsonResponse({"code": 0, "total": 0, "data": []})

        unit_tids = [r["tid"] for r in rows]
        placeholders = ",".join(["?"] * len(unit_tids))

        where, params = build_meeting_filter_sql(stat_type, range_name, unit_tids)

        cursor.execute(
            f"""
            SELECT COUNT(DISTINCT r.RSID)
            FROM RS_INFO r
            INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID
            WHERE u.DEPARTMENTID IN ({placeholders}) {where}
            """,
            params,
        )
        total = cursor.fetchone()[0]

        offset = (page - 1) * page_size
        cursor.execute(
            f"""
            SELECT DISTINCT r.RSID, r.XM, r.XB, r.CSNY, r.WORKTIME, r.RYBH, r.JOBUNIT
            FROM RS_INFO r
            INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID
            WHERE u.DEPARTMENTID IN ({placeholders}) {where}
            ORDER BY r.XM
            OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
            """,
            params,
        )
        cols = [c[0] for c in cursor.description]
        page_persons = [dict(zip(cols, r)) for r in cursor.fetchall()]

        rsids = [p["RSID"] for p in page_persons]
        records_map = build_detail_records(cursor, rsids)

        out = []
        for p in page_persons:
            rsid = p["RSID"]
            recs = records_map.get(rsid, [])
            valid_met = sum(1 for r in recs if r["status"] == "有效")
            pending = sum(1 for r in recs if r["status"] == "待上会")
            status = "已上会" if valid_met >= 1 else "未上会"
            out.append(
                {
                    "rsid": rsid,
                    "XM": p.get("XM", ""),
                    "XB": p.get("XB", ""),
                    "CSNY": p.get("CSNY", ""),
                    "WORKTIME": p.get("WORKTIME", ""),
                    "RYBH": p.get("RYBH", ""),
                    "JOBUNIT": p.get("JOBUNIT", ""),
                    "status": status,
                    "valid_count": valid_met,
                    "pending_count": pending,
                    "records": recs,
                }
            )

        cursor.close()
        return JsonResponse({"code": 0, "total": total, "data": out})
    except Exception as e:
        logger.error(f"meeting_stats detail_by_range error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@archive_user_required
def export_api(request):
    tids_str = request.GET.get("tids", "")
    tids = [t for t in tids_str.split(",") if t]
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        if tids:
            rows = get_unit_stats(cursor, tids)
            unit_tids = [r["tid"] for r in rows]
            stats = get_meeting_dimensions_stats(cursor, unit_tids)
        else:
            cursor.execute("""
                SELECT p.BMMC AS TNAME, COUNT(DISTINCT u.RSID) AS CNT
                FROM DEPART p
                INNER JOIN DEPART c ON p.bm = c.PID
                INNER JOIN USERS_DEPARTMENT u ON c.bm = u.DEPARTMENTID
                WHERE p.PID = -1
                GROUP BY p.BMMC
                ORDER BY CNT DESC
            """)
            stats = {"summary": {"总人数": sum(r[1] for r in cursor.fetchall())}}
            rows = []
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

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        rows = get_unit_stats(cursor, tids)
        if not rows:
            cursor.close()
            return HttpResponse("无数据", status=404)
        unit_tids = [r["tid"] for r in rows]
        placeholders = ",".join(["?"] * len(unit_tids))

        where, params = "", list(unit_tids)
        if stat_type and range_name:
            where, params = build_meeting_filter_sql(stat_type, range_name, unit_tids)

        cursor.execute(
            f"""
            SELECT DISTINCT r.RSID, r.XM, r.XB, r.CSNY, r.WORKTIME, r.RYBH, r.JOBUNIT
            FROM RS_INFO r
            INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID
            WHERE u.DEPARTMENTID IN ({placeholders}) {where}
            ORDER BY r.XM
            """,
            params,
        )
        cols = [c[0] for c in cursor.description]
        persons = [dict(zip(cols, r)) for r in cursor.fetchall()]
        rsids = [p["RSID"] for p in persons]
        records_map = build_detail_records(cursor, rsids)
        cursor.close()

        for p in persons:
            recs = records_map.get(p["RSID"], [])
            p["records"] = recs
            p["valid_count"] = sum(1 for r in recs if r["status"] == "有效")
            p["status"] = "已上会" if p["valid_count"] >= 1 else "未上会"

        buf = generate_detail_excel(persons)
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
