"""
档案扫描查看：扫描页 + PDF 生成 + 下载
this: main/views/archives/image/scan_viewer.py
html: templates/archives/image/scan_viewer.html
mssql: RS_INFO, RS_ARCHINFO
route: /archives/image/scan/, /archives/image/api/scan-pdf/, /archives/image/api/scan-generate-pdf/, /archives/image/api/scan-check/
permission: @archive_perm_required + 手动 _rsid_in_perm
note: 查看某人的档案扫描件；生成 PDF 用 scan_service.py；PDF 缓存到磁盘；支持原始(YS)和高清(GQ)双轨生成
"""

import os
import json
import zipfile
import logging
from io import BytesIO
from datetime import datetime
from urllib.parse import quote

from django.http import (
    JsonResponse,
    HttpResponse,
    FileResponse,
    Http404,
    StreamingHttpResponse,
)
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.conf import settings

from main.utils import _get_conn
from main.utils.decorators import archive_perm_required, _is_admin, _rsid_in_perm
from main.views.archives.image.scan_service import (
    get_or_generate_pdf,
    check_scan_exists,
    build_pdf_path,
    IMAGE_TYPES,
)

logger = logging.getLogger(__name__)


@login_required
@archive_perm_required
def scan_page(request):
    """档案扫描查看页面入口"""
    return render(request, "archives/image/scan_viewer.html")


@login_required
@archive_perm_required
def api_person_info(request):
    """根据 rsid 查人员姓名"""
    rsid = request.GET.get("rsid", "").strip()
    if not rsid:
        return JsonResponse({"code": 400, "msg": "缺少rsid"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT XM FROM RS_INFO WHERE RSID = ?", (int(rsid),))
        row = cursor.fetchone()
        cursor.close()

        if not row:
            return JsonResponse({"code": 404, "msg": "人员不存在"})

        return JsonResponse({"code": 0, "data": {"name": row[0] or ""}})
    except Exception as e:
        logger.error(f"person info error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required
def api_check_scan(request):
    """检查是否已扫描（增加高清件检测）"""
    image_type = request.GET.get("image_type", "YS")
    rsid = request.GET.get("rsid", "")
    fl = request.GET.get("fl", "")
    archid = request.GET.get("archid", "")

    if image_type not in IMAGE_TYPES:
        return JsonResponse({"code": 400, "msg": f"不支持的图像类型: {image_type}"})

    # fl/archid 必须是整数（防路径穿越，后端独立校验，不依赖前端）
    try:
        fl_int = int(fl)
        archid_int = int(archid)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "fl/archid 格式错误"})

    is_scanned, count = check_scan_exists(image_type, rsid, fl_int, archid_int)

    # 顺带查一下高清目录是否存在
    has_hd = False
    if is_scanned and image_type == "YS":
        has_hd, _ = check_scan_exists("GQ", rsid, fl_int, archid_int)

    return JsonResponse(
        {"code": 0, "is_scanned": is_scanned, "image_count": count, "has_hd": has_hd}
    )


@login_required
@archive_perm_required
def api_generate_pdf(request):
    """生成/获取PDF（支持原始/高清双轨）"""
    image_type = request.GET.get("image_type", "YS")
    rsid = request.GET.get("rsid", "")
    fl = request.GET.get("fl", "")
    archid = request.GET.get("archid", "")
    force = request.GET.get("force", "0") == "1"
    page_size = request.GET.get("page_size", settings.SCAN_PDF_PAGE_SIZE)
    vertical = request.GET.get("vertical", "1") == "1"
    use_hd = request.GET.get("hd", "0") == "1"  # 接收高清参数

    if image_type not in IMAGE_TYPES:
        return JsonResponse({"code": 400, "msg": f"不支持的图像类型: {image_type}"})

    # fl/archid 必须是整数（防路径穿越，后端独立校验，不依赖前端）
    try:
        fl_int = int(fl)
        archid_int = int(archid)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "fl/archid 格式错误"})

    success, result = get_or_generate_pdf(
        image_type=image_type,
        rsid=rsid,
        fl=fl_int,
        archid=archid_int,
        page_size=page_size,
        vertical=vertical,
        force_regenerate=force,
        use_hd=use_hd,  # 传给底层
    )

    if success:
        hd_query = "&hd=1" if use_hd else ""
        return JsonResponse(
            {
                "code": 0,
                "success": True,
                "pdf_url": f"/archives/image/api/scan-pdf/?image_type={image_type}&rsid={rsid}&fl={fl_int}&archid={archid_int}{hd_query}",
            }
        )
    else:
        return JsonResponse({"code": 0, "success": False, "message": result})


@login_required
@archive_perm_required
def serve_pdf(request):
    """提供 PDF 文件流，支持读取 PDF 或 PDF_HD 目录"""
    rsid = request.GET.get("rsid", "")
    archid = request.GET.get("archid", "")
    use_hd = request.GET.get("hd", "0") == "1"

    if "?" in archid:
        archid = archid.split("?")[0]
    if "&" in archid:
        archid = archid.split("&")[0]

    if not rsid or not archid:
        raise Http404

    # rsid/archid 必须是整数（防路径穿越，后端独立校验，不依赖前端）
    try:
        rsid_int = int(rsid)
        archid_int = int(archid)
    except (ValueError, TypeError):
        raise Http404("rsid/archid 格式错误")

    pdf_path = build_pdf_path(rsid_int, archid_int, hd=use_hd)

    if not os.path.exists(pdf_path):
        raise Http404("PDF不存在")

    response = FileResponse(open(pdf_path, "rb"), content_type="application/pdf")
    response["Content-Disposition"] = "inline"
    response["Cache-Control"] = "public, max-age=3600"
    return response


@login_required
@csrf_exempt
def api_batch_generate_pdf(request):
    """批量生成某人员所有已扫描材料的PDF（SSE 流式返回进度），支持双轨批量"""
    if request.method != "POST":
        return JsonResponse({"code": 405})

    try:
        data = json.loads(request.body)
        rsid = str(data.get("rsid", "")).strip()
        use_hd = bool(data.get("use_hd", False))
    except:
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    if not rsid:
        return JsonResponse({"code": 400, "msg": "缺少rsid"})

    # 手动权限校验（rsid 在 body 里，装饰器拿不到）
    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid, archive_user):
            return JsonResponse({"code": 403, "msg": "无权限"})

    def event_stream():
        conn = None
        try:
            conn = _get_conn()
            cursor = conn.cursor()

            cursor.execute(
                "SELECT ARCHID, FL FROM RS_ARCHINFO WHERE RSID = ? ORDER BY FL, XH",
                (int(rsid),),
            )
            rows = cursor.fetchall()
            cursor.close()

            if not rows:
                yield f"data: {json.dumps({'done': True, 'total': 0, 'success': 0, 'skipped': 0, 'failed': 0, 'msg': '该人员无档案材料'})}\n\n"
                return

            scanned_items = []
            for archid, fl in rows:
                archid = str(archid)
                fl = str(fl) if fl else ""
                is_scanned, _ = check_scan_exists("YS", rsid, fl, archid)
                if is_scanned:
                    scanned_items.append((archid, fl))

            total = len(scanned_items)
            if total == 0:
                yield f"data: {json.dumps({'done': True, 'total': 0, 'success': 0, 'skipped': 0, 'failed': 0, 'msg': '该人员无已扫描材料'})}\n\n"
                return

            yield f"data: {json.dumps({'start': True, 'total': total})}\n\n"

            success = 0
            skipped = 0
            failed = 0
            current = 0

            for archid, fl in scanned_items:
                current += 1

                pdf_path = build_pdf_path(rsid, archid, hd=use_hd)
                # 高清模式下，即使存在也不跳过，强制刷新一下（因为可能刚转换了部分页）
                if os.path.exists(pdf_path) and not use_hd:
                    skipped += 1
                    yield f"data: {json.dumps({'current': current, 'total': total, 'archid': archid, 'status': 'skipped'})}\n\n"
                    continue

                ok, result = get_or_generate_pdf(
                    image_type="YS",
                    rsid=rsid,
                    fl=fl,
                    archid=archid,
                    force_regenerate=False,
                    use_hd=use_hd,
                )
                if ok:
                    success += 1
                    yield f"data: {json.dumps({'current': current, 'total': total, 'archid': archid, 'status': 'success'})}\n\n"
                else:
                    failed += 1
                    yield f"data: {json.dumps({'current': current, 'total': total, 'archid': archid, 'status': 'failed', 'msg': result})}\n\n"

            yield f"data: {json.dumps({'done': True, 'total': total, 'success': success, 'skipped': skipped, 'failed': failed})}\n\n"

        except Exception as e:
            logger.error(f"批量生成PDF失败: {e}")
            yield f"data: {json.dumps({'done': True, 'error': str(e)})}\n\n"
        finally:
            if conn:
                try:
                    conn.close()
                except:
                    pass

    response = StreamingHttpResponse(event_stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


# ==================== ZIP 打包下载 ====================

CN_NUM_MAP = {
    "一": "1",
    "二": "2",
    "三": "3",
    "四": "4",
    "五": "5",
    "六": "6",
    "七": "7",
    "八": "8",
    "九": "9",
    "十": "10",
}


def _normalize_jbbh(jbbh):
    """把 JBBH 的中文数字转成阿拉伯数字：一→1，十→10"""
    if not jbbh:
        return ""
    s = str(jbbh).strip()
    if s.startswith("十"):
        if len(s) == 1:
            s = "10"
        else:
            s = "1" + CN_NUM_MAP.get(s[1], s[1])
    else:
        s = CN_NUM_MAP.get(s, s)
    return s


@login_required
@archive_perm_required
def api_download_zip(request):
    """下载该人员档案 PDF 压缩包，支持混合打包高清版"""
    rsid = request.GET.get("rsid", "").strip()
    include_hd = request.GET.get("include_hd", "0") == "1"

    if not rsid:
        return JsonResponse({"code": 400, "msg": "缺少rsid"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        cursor.execute("SELECT XM FROM RS_INFO WHERE RSID = ?", (int(rsid),))
        row = cursor.fetchone()
        if not row:
            cursor.close()
            return JsonResponse({"code": 404, "msg": "人员不存在"})
        person_name = (row[0] or rsid).strip()
        for ch in ["\\", "/", ":", "*", "?", '"', "<", ">", "|"]:
            person_name = person_name.replace(ch, "_")

        cursor.execute(
            """
            SELECT a.ARCHID, a.CLTM, a.XH, c.JBBH
            FROM RS_ARCHINFO a
            LEFT JOIN CATETREE c ON a.FL = c.FL
            WHERE a.RSID = ?
            ORDER BY a.FL, a.XH
        """,
            (int(rsid),),
        )
        materials = cursor.fetchall()
        cursor.close()

        if not materials:
            return JsonResponse({"code": 400, "msg": "该人员无档案材料"})

        buffer = BytesIO()
        added = 0
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            for archid, cltm, xh, jbbh in materials:
                # 分别检查原始 PDF 和高清 PDF 是否生成
                pdf_path = build_pdf_path(rsid, str(archid), hd=False)
                hd_pdf_path = build_pdf_path(rsid, str(archid), hd=True)

                if not os.path.exists(pdf_path) and not os.path.exists(hd_pdf_path):
                    continue

                jbbh_str = _normalize_jbbh(jbbh)
                cltm_str = (cltm or str(archid)).strip()
                xh_str = str(xh) if xh is not None else ""

                for ch in ["\\", "/", ":", "*", "?", '"', "<", ">", "|"]:
                    cltm_str = cltm_str.replace(ch, "_")

                prefix_parts = []
                if jbbh_str:
                    prefix_parts.append(jbbh_str)
                if xh_str:
                    prefix_parts.append(xh_str)
                prefix = "-".join(prefix_parts)

                if prefix:
                    filename = f"{prefix}_{cltm_str}.pdf"
                else:
                    filename = f"{cltm_str}.pdf"

                # 1. 打包原始件
                if os.path.exists(pdf_path):
                    arcname = f"{person_name}/原始件/{filename}"
                    base_name, ext = os.path.splitext(arcname)
                    counter = 1
                    while arcname in zf.namelist():
                        arcname = f"{base_name}({counter}){ext}"
                        counter += 1
                    zf.write(pdf_path, arcname)
                    added += 1

                # 2. 打包高清件（如果前端要求，且高清文件存在）
                if include_hd and os.path.exists(hd_pdf_path):
                    arcname = f"{person_name}/高清件/{filename}"
                    base_name, ext = os.path.splitext(arcname)
                    counter = 1
                    while arcname in zf.namelist():
                        arcname = f"{base_name}({counter}){ext}"
                        counter += 1
                    zf.write(hd_pdf_path, arcname)
                    added += 1

        if added == 0:
            return JsonResponse({"code": 400, "msg": "该人员无已生成的PDF"})

        buffer.seek(0)

        zip_filename = f"{person_name}_档案_{datetime.now().strftime('%Y%m%d')}.zip"
        resp = HttpResponse(buffer.read(), content_type="application/zip")
        resp["Content-Disposition"] = (
            f"attachment; filename*=UTF-8''{quote(zip_filename)}"
        )
        return resp

    except Exception as e:
        logger.error(f"打包下载失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()
