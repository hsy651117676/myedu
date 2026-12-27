"""
this: main/views/business/archive_stats.py
note:
"""

import json
from urllib.parse import quote
from datetime import datetime
import hashlib
import logging

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from main.cache import redis_cache as cache

from main.utils.decorators import archive_user_required
from main.utils import _get_conn
from main.utils.retire_utils import (
    BASIS_FLEX,
    BASIS_LEGAL,
    BASIS_ORIGINAL,
    RETIRE_BASES,
    calc_retire_times,
    clean_tids,
    extract_year,
)

from main.views.business.archive_stats_service import (
    get_full_tree,
    get_unit_stats,
    get_persons_by_tid,
    build_filter_sql,
    get_all_dimensions_stats,
)
from main.views.business.archive_stats_excel import (
    generate_summary_excel,
    generate_detail_excel,
)

logger = logging.getLogger(__name__)


def _fill_retire_fields(p, basis=BASIS_LEGAL):
    """
    给一条人员记录填上三种口径的预计退休时间，并把"预计退休时间"定成当前查看的那档。
    三列分开给，明细和导出就能看出"不延迟 / 法定 / 弹性延迟"的差别。
    """
    times = calc_retire_times(p.get("CSNY"), p.get("XB"), p.get("JRSJ"))
    p["退休(不延迟)"] = times.get(BASIS_ORIGINAL, "")
    p["退休(法定)"] = times.get(BASIS_LEGAL, "")
    p["退休(弹性延迟)"] = times.get(BASIS_FLEX, "")
    p["预计退休时间"] = times.get(basis, "")
    return p


@login_required
def page(request):
    return render(request, "business/archive_stats.html")


@login_required
@archive_user_required
def stats_api(request):
    cache_key = "archive_stats_full_tree"
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse(cached)

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        tree_data = get_full_tree(cursor)
        result = {"code": 0, **tree_data}
        cursor.close()
        cache.set(cache_key, result, 3600)
        return JsonResponse(result)
    except Exception as e:
        logger.error(f"stats_api error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_user_required
def detail_api(request):
    tid = request.GET.get("tid", "")
    if not tid:
        return JsonResponse({"code": 400, "msg": "缺少tid"})

    cache_key = f"archive_stats_detail:{tid}"
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse({"code": 0, "data": cached})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        rows = get_persons_by_tid(cursor, tid)
        cursor.close()
        cache.set(cache_key, rows, 3600)
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@csrf_exempt
@login_required
@archive_user_required
def checked_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
        tids = data.get("tids", [])
    except:
        return JsonResponse({"code": 400})

    tids = clean_tids(tids)
    if not tids:
        return JsonResponse(
            {
                "code": 0,
                "summary": {"总人数": 0},
                "age": [],
                "work": [],
                "edu": [],
                "title": [],
                "pol": [],
                "identity": [],
                "zw": [],
                "retire": [],
            }
        )

    sorted_tids = ",".join(sorted(tids))
    tids_hash = hashlib.md5(sorted_tids.encode("utf-8")).hexdigest()
    cache_key = f"archive_stats_checked:{tids_hash}"

    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse(cached)

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        rows = get_unit_stats(cursor, tids)
        if not rows:
            cursor.close()
            return JsonResponse(
                {
                    "code": 0,
                    "summary": {"总人数": 0},
                    "age": [],
                    "work": [],
                    "edu": [],
                    "title": [],
                    "pol": [],
                    "identity": [],
                    "zw": [],
                    "retire": [],
                }
            )

        unit_tids = [r["tid"] for r in rows]
        result = get_all_dimensions_stats(cursor, unit_tids)
        result["code"] = 0
        cursor.close()

        cache.set(cache_key, result, 300)
        return JsonResponse(result)
    except Exception as e:
        logger.error(f"checked_api error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@csrf_exempt
@login_required
@archive_user_required
def detail_by_range_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
        tids = data.get("tids", [])
        stat_type = data.get("type", "age")
        range_name = data.get("range", "")
        sub_name = data.get("sub", "") or ""
        page = int(data.get("page", 1))
        page_size = int(data.get("page_size", 30))
    except:
        return JsonResponse({"code": 400})

    tids = clean_tids(tids)
    if not tids:
        return JsonResponse({"code": 0, "total": 0, "data": []})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        rows = get_unit_stats(cursor, tids)
        unit_tids = [str(r["tid"]) for r in rows]
        if not unit_tids:
            return JsonResponse({"code": 0, "total": 0, "data": []})

        placeholders = ",".join(["?"] * len(unit_tids))

        if stat_type == "retire":
            year = int(range_name.replace("年", ""))
            # 看的是哪一档：不延迟 / 法定 / 弹性延迟
            basis = data.get("basis") or BASIS_LEGAL
            if basis not in RETIRE_BASES:
                basis = BASIS_LEGAL
            cursor.execute(
                f"SELECT DISTINCT r.RSID, r.XM, r.XB, r.CSNY, r.ZZMM, r.JOBUNIT, r.RYBH, r.WORKTIME, r.RYLB, r.JRSJ, r.WHCD, r.ZYZC FROM RS_INFO r INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID WHERE u.DEPARTMENTID IN ({placeholders})",
                unit_tids,
            )
            cols = [c[0] for c in cursor.description]
            all_persons = [dict(zip(cols, r)) for r in cursor.fetchall()]
            persons = []
            current_year = datetime.now().year
            for p in all_persons:
                _fill_retire_fields(p, basis)
                ret_str = p["预计退休时间"]
                if ret_str and int(ret_str[:4]) == year:
                    by = extract_year(p.get("CSNY"))
                    p["年龄"] = (current_year - by) if by else ""
                    wy = extract_year(p.get("WORKTIME"))
                    p["工龄"] = (current_year - wy) if wy else ""
                    p["退休口径"] = basis
                    persons.append(p)
            total = len(persons)

            start = (page - 1) * page_size
            page_data = persons[start : start + page_size]

        else:
            sql_where, params = build_filter_sql(
                stat_type, range_name, unit_tids, sub_name
            )

            cursor.execute(
                f"SELECT COUNT(DISTINCT r.RSID) FROM RS_INFO r INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID WHERE u.DEPARTMENTID IN ({placeholders}) {sql_where}",
                params,
            )
            total = cursor.fetchone()[0]

            offset = (page - 1) * page_size
            sql_page = f"""
                SELECT DISTINCT r.XM, r.XB, r.CSNY, r.ZZMM, r.JOBUNIT, r.RYBH, r.WORKTIME, r.RYLB, r.JRSJ, r.WHCD, r.ZYZC
                FROM RS_INFO r 
                INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID 
                WHERE u.DEPARTMENTID IN ({placeholders}) {sql_where} 
                ORDER BY r.XM
                OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
            """
            cursor.execute(sql_page, params)
            cols = [c[0] for c in cursor.description]
            page_data = [dict(zip(cols, r)) for r in cursor.fetchall()]

            current_year = datetime.now().year
            for p in page_data:
                by = extract_year(p.get("CSNY"))
                p["年龄"] = (current_year - by) if by else ""
                wy = extract_year(p.get("WORKTIME"))
                p["工龄"] = (current_year - wy) if wy else ""
                _fill_retire_fields(p, BASIS_LEGAL)

        cursor.close()
        return JsonResponse({"code": 0, "total": total, "data": page_data})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_user_required
def export_api(request):
    tids_str = request.GET.get("tids", "")
    tids = [t for t in tids_str.split(",") if t]
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        if tids:
            rows = get_unit_stats(cursor, tids)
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
            rows = [{"tname": r[0], "人数": r[1]} for r in cursor.fetchall()]
        cursor.close()

        buf = generate_summary_excel(rows)
        filename = f"档案库存统计_{datetime.now().strftime('%Y%m%d')}.xlsx"
        resp = HttpResponse(
            buf.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
        return resp
    finally:
        if conn:
            conn.close()


@login_required
@archive_user_required
def export_detail_api(request):
    tids_str = request.GET.get("tids", "")
    stat_type = request.GET.get("type", "")
    range_name = request.GET.get("range", "")
    sub_name = request.GET.get("sub", "") or ""
    tids = [t for t in tids_str.split(",") if t]

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        rows = get_unit_stats(cursor, tids)
        if not rows:
            return HttpResponse("无数据", status=404)
        unit_tids = [str(r["tid"]) for r in rows]
        placeholders = ",".join(["?"] * len(unit_tids))

        if stat_type == "retire" and range_name:
            year = int(range_name.replace("年", ""))
            cursor.execute(
                f"SELECT DISTINCT r.XM, r.XB, r.CSNY, r.WORKTIME, r.ZZMM, r.WHCD, r.ZYZC, r.RYLB, r.JRSJ, r.ZW, r.RYBH, r.SFZH, r.IDCARD, r.JOBUNIT, r.MZ, r.JG, r.TZSJ FROM RS_INFO r INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID WHERE u.DEPARTMENTID IN ({placeholders})",
                unit_tids,
            )
            cols = [c[0] for c in cursor.description]
            all_persons = [dict(zip(cols, r)) for r in cursor.fetchall()]
            persons = []
            basis = request.GET.get("basis") or BASIS_LEGAL
            if basis not in RETIRE_BASES:
                basis = BASIS_LEGAL
            for p in all_persons:
                _fill_retire_fields(p, basis)
                ret_str = p["预计退休时间"]
                if ret_str and int(ret_str[:4]) == year:
                    p["退休口径"] = basis
                    persons.append(p)
        else:
            sql_where, params = "", list(unit_tids)
            if stat_type and range_name:
                sql_where, params = build_filter_sql(
                    stat_type, range_name, unit_tids, sub_name
                )

            sql_export = f"""
                SELECT DISTINCT r.XM, r.XB, r.CSNY, r.WORKTIME, r.ZZMM, r.WHCD, r.ZYZC, r.RYLB, r.JRSJ, r.ZW, r.RYBH, r.SFZH, r.IDCARD, r.JOBUNIT, r.MZ, r.JG, r.TZSJ
                FROM RS_INFO r INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID
                WHERE u.DEPARTMENTID IN ({placeholders}) {sql_where}
                ORDER BY r.XM
            """
            cursor.execute(sql_export, params)
            cols = [c[0] for c in cursor.description]
            persons = [dict(zip(cols, r)) for r in cursor.fetchall()]

            for p in persons:
                _fill_retire_fields(p, BASIS_LEGAL)

        cursor.close()

        buf = generate_detail_excel(persons)
        filename = f"档案库存人员_{datetime.now().strftime('%Y%m%d')}.xlsx"
        resp = HttpResponse(
            buf.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
        return resp
    finally:
        if conn:
            conn.close()
