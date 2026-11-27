"""
this:myedu/main/views/archivesSystem/common_files_browse.py
html:myedu/templates/archivesSystem/common_files_browse.html
功能：常用文件 - 浏览查询页的视图与 API：类别 / 年度下拉、按文号 / 姓名 /
      概要分页查询、文件下载（PDF / Word / Excel 在线预览）。
"""

import logging
import mimetypes
import os
from urllib.parse import quote

from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import render

from . import common_files_service as service

logger = logging.getLogger(__name__)


@login_required
def browse_page(request):
    return render(request, "archivesSystem/common_files_browse.html")


@login_required
def categories_api(request):
    try:
        return JsonResponse({"code": 0, "data": service.get_categories()})
    except Exception as e:
        logger.exception("查询类别失败")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
def years_api(request):
    """按类别返回可选年度（Year 列已为 int，0 为占位值不放入下拉）。"""
    category = request.GET.get("category", "").strip()
    conn = None
    try:
        conn = service._conn()
        cursor = conn.cursor()
        if category:
            cursor.execute(
                "SELECT DISTINCT Year FROM CommonFiles "
                "WHERE Category=? AND IsActive=1 AND COALESCE(FileNo,'')<>? "
                "AND ISNULL(FileName,'')<>'' AND Year<>0 "
                "ORDER BY Year",
                (category, service.PLACEHOLDER_FILE_NO),
            )
        else:
            cursor.execute(
                "SELECT DISTINCT Year FROM CommonFiles "
                "WHERE IsActive=1 AND COALESCE(FileNo,'')<>? "
                "AND ISNULL(FileName,'')<>'' AND Year<>0 ORDER BY Year",
                (service.PLACEHOLDER_FILE_NO,),
            )
        data = [str(r[0]) for r in cursor.fetchall() if r[0]]
        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        logger.exception("查询年度失败")
        return JsonResponse({"code": 500, "msg": str(e), "data": []})
    finally:
        if conn:
            conn.close()


@login_required
def list_api(request):
    try:
        rows, total = service.query_files_flat(
            category=request.GET.get("category", "").strip(),
            year=request.GET.get("year", "").strip(),
            keyword=request.GET.get("keyword", "").strip(),
            file_no=request.GET.get("fileNo", "").strip(),
            person_name=request.GET.get("personName", "").strip(),
            summary=request.GET.get("summary", "").strip(),
            page=service._int_param(request.GET.get("page"), 1),
            page_size=service._int_param(request.GET.get("pageSize"), 20, 1),
        )
        return JsonResponse({"code": 0, "data": rows, "total": total})
    except Exception as e:
        logger.exception("查询文件列表失败")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
def download_api(request):
    file_id = request.GET.get("id", "").strip()
    if not file_id:
        raise Http404("参数不完整")

    file_path, file_name = service.get_file_info(file_id)
    if not file_path:
        raise Http404("文件不存在")

    full_path = service.build_full_path(file_path)
    base_abs = os.path.abspath(service.BASE_DIR)
    if not full_path or not os.path.abspath(full_path).startswith(base_abs + os.sep):
        raise Http404("文件路径非法")
    if not os.path.isfile(full_path):
        raise Http404("文件未找到")

    content_type, _ = mimetypes.guess_type(file_name or full_path)
    content_type = content_type or "application/octet-stream"

    resp = FileResponse(open(full_path, "rb"), content_type=content_type)
    # 中文文件名走 RFC 5987，避免浏览器解析乱码
    resp["Content-Disposition"] = "inline; filename*=UTF-8''" + quote(
        file_name or os.path.basename(full_path)
    )
    return resp
