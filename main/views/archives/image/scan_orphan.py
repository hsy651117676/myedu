# -*- coding: utf-8 -*-
"""
孤立扫描清查（页面 + 接口）——档案图像维护
this: myedu/main/views/archives/image/scan_orphan.py
html: templates/archives/image/orphan_audit.html
mssql: RS_ARCHINFO, RS_DESCRIPT_{rsid}, RS_INFO, USERS_DEPARTMENT, IMAGE_ORPHAN_SCAN
route: /archives/image/orphan-audit/
       /archives/image/api/orphan-audit/units/
       /archives/image/api/orphan-audit/run/
       /archives/image/api/orphan-audit/progress/
       /archives/image/api/orphan-audit/result/
permission: @login_required + @archive_perm_required（页面）；接口非管理员限本单位
note: 按“单位”整体清查（本单位下所有人员一次清完），不逐人勾选。
      发现/登记/搬运/删记录全在 orphan_service，本模块只做入口与进度。
      删除由管理员在 /archivesSystem/orphan-clean/ 决定，这里只隔离不销毁。
"""

import json
import logging

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from main.utils import _get_conn
from main.utils.decorators import _is_admin, archive_perm_required

from main.views.archives.image import orphan_service as svc

logger = logging.getLogger(__name__)


# ==================== 页面 ====================


@login_required
@archive_perm_required
def page(request):
    return render(request, "archives/image/orphan_audit.html")


# ==================== 辅助 ====================


def _my_depart(request):
    archive_user = request.session.get("archive_user", {}) or {}
    try:
        return int(archive_user.get("depart_id") or 0)
    except (TypeError, ValueError):
        return 0


def _can_operate(request, unit_id):
    """管理员可任意单位；普通用户只能本单位"""
    if _is_admin(request):
        return True
    return _my_depart(request) and int(unit_id) == _my_depart(request)


def _pos_int(value, default):
    """取正整数参数，非法或 <=0 时回默认值"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return n if n > 0 else default


def _names_of(rsids):
    """RSID -> {"xm": 姓名, "rybh": 人员编号}"""
    rsids = [int(r) for r in rsids if r is not None]
    out = {}
    for i in range(0, len(rsids), 500):
        chunk = rsids[i : i + 500]
        placeholders = ",".join(["?"] * len(chunk))
        conn = _get_conn()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT RSID, XM, RYBH FROM RS_INFO WHERE RSID IN (%s)" % placeholders,
                chunk,
            )
            for r in cursor.fetchall():
                if r[0] is not None:
                    out[int(r[0])] = {"xm": r[1] or "", "rybh": r[2] or ""}
        finally:
            cursor.close()
    return out


# ==================== 接口 ====================


@login_required
@require_GET
def units_api(request):
    """单位下拉：管理员全部，普通用户只本单位"""
    try:
        units = svc.list_units()
    except Exception as e:
        logger.exception("读取单位列表失败")
        return JsonResponse({"code": 500, "msg": str(e)})

    is_admin = _is_admin(request)
    my_depart = _my_depart(request)
    if not is_admin:
        units = [u for u in units if str(u.get("序号")) == str(my_depart)]
    return JsonResponse(
        {
            "code": 0,
            "data": units,
            "is_admin": is_admin,
            "my_unit": my_depart,
        }
    )


@login_required
@csrf_exempt
@require_POST
def run_api(request):
    """开始本单位整体清查（后台线程跑，前端轮询 progress）"""
    try:
        body = json.loads(request.body or "{}")
    except (ValueError, TypeError):
        body = {}
    unit_id = body.get("unit_id") or request.POST.get("unit_id") or ""
    try:
        unit_id = int(unit_id)
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "缺少单位"})

    if not _can_operate(request, unit_id):
        return JsonResponse({"code": 403, "msg": "只能清查本单位"})

    op_user = request.session.get("archive_user", {}).get("xm") or getattr(
        request.user, "username", ""
    )
    try:
        job_id, reused = svc.start_unit_job(unit_id, op_user or "")
    except Exception as e:
        logger.exception("启动清查任务失败 unit=%s", unit_id)
        return JsonResponse({"code": 500, "msg": str(e)})

    return JsonResponse({"code": 0, "job_id": job_id, "reused": reused})


@login_required
@require_GET
def progress_api(request):
    job_id = (request.GET.get("job_id") or "").strip()
    if not job_id:
        return JsonResponse({"code": 400, "msg": "缺少 job_id"})
    data = svc.job_progress(job_id)
    if not data:
        return JsonResponse({"code": 404, "msg": "任务不存在或已过期"})

    if not _can_operate(request, data.get("unit_id") or 0):
        return JsonResponse({"code": 403, "msg": "无权查看"})

    return JsonResponse(
        {
            "code": 0,
            "data": {
                "job_id": job_id,
                "status": data.get("status"),
                "unit_id": data.get("unit_id"),
                "unit_name": data.get("unit_name") or "",
                "total": data.get("total") or 0,
                "done": data.get("done") or 0,
                "picked": data.get("picked") or 0,
                "pages": data.get("pages") or 0,
                "bytes": data.get("bytes") or 0,
                # 失败明细可能很长，进度里只给数量，明细走 result
                "failed_count": len(data.get("failed") or []),
                "started": data.get("started") or "",
                "finished": data.get("finished") or "",
                "error": data.get("error") or "",
            },
        }
    )


@login_required
@require_GET
def result_api(request):
    """本次清查的结果明细（真分页）：只回当前页的件，失败明细整体回（一般很少）"""
    job_id = (request.GET.get("job_id") or "").strip()
    if not job_id:
        return JsonResponse({"code": 400, "msg": "缺少 job_id"})
    data = svc.job_progress(job_id)
    if not data:
        return JsonResponse({"code": 404, "msg": "任务不存在或已过期"})

    if not _can_operate(request, data.get("unit_id") or 0):
        return JsonResponse({"code": 403, "msg": "无权查看"})

    ids = [int(i) for i in (data.get("ids") or []) if i is not None]
    ids.sort(reverse=True)  # 最新的件在前，和列表展示顺序一致
    total = len(ids)

    page = _pos_int(request.GET.get("page"), 1)
    size = _pos_int(request.GET.get("size"), 20)
    size = 20 if size < 1 else min(size, 200)
    start = (page - 1) * size
    page_ids = ids[start : start + size]

    rows = svc.fetch_orphans(page_ids) if page_ids else []
    if rows:
        names = _names_of([r.get("RSID") for r in rows])
        for r in rows:
            info = names.get(int(r["RSID"])) if r.get("RSID") is not None else None
            r["NAME"] = info["xm"] if info else ""
            r["RYBH"] = info["rybh"] if info else ""
        # fetch_orphans 已按 ID DESC 排，这里保序兜底
        order = {int(i): n for n, i in enumerate(page_ids)}
        rows.sort(key=lambda r: order.get(int(r["ID"]), 0))

    failed = data.get("failed") or []
    return JsonResponse(
        {
            "code": 0,
            "data": rows,
            "total": total,
            "page": page,
            "size": size,
            "failed": failed,
            "summary": {
                "status": data.get("status"),
                "total": data.get("total") or 0,
                "done": data.get("done") or 0,
                "picked": data.get("picked") or 0,
                "pages": data.get("pages") or 0,
                "bytes": data.get("bytes") or 0,
                "failed": len(failed),
                "started": data.get("started") or "",
                "finished": data.get("finished") or "",
                "error": data.get("error") or "",
            },
        }
    )
