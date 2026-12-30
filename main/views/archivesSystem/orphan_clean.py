# -*- coding: utf-8 -*-
"""
孤立扫描清理（页面 + 接口）——档案系统管理（仅管理员）
this: myedu/main/views/archivesSystem/orphan_clean.py
html: templates/archivesSystem/orphan_clean.html
mssql: IMAGE_ORPHAN_SCAN, RS_INFO, USERS_DEPARTMENT, DEPART
route: /archivesSystem/orphan-clean/
       /archivesSystem/api/orphan-clean/list/
       /archivesSystem/api/orphan-clean/thumb/
       /archivesSystem/api/orphan-clean/preview/
       /archivesSystem/api/orphan-clean/delete/
permission: @login_required + 手动 _is_admin（JSON 接口返回 403，不回 HTML）
note: 清查页只做“隔离”，删除权在这里：管理员看过缩略图（从隔离区解密读）后决定删不删。
      删除 = 删 {ORPHAN}/{ys|gq}/{ID} 两个目录 + 状态置已删除，记录留作审计，不回写、不可恢复。
"""

import logging
import os

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from main.utils import _get_conn
from main.utils.decorators import _is_admin

from main.views.archives.image import orphan_service as svc
from main.views.archives.image.scan_service import decrypt_image_bytes

logger = logging.getLogger(__name__)


# ==================== 页面 ====================


@login_required
def page(request):
    if not _is_admin(request):
        return render(request, "archives/no_permission.html")
    return render(request, "archivesSystem/orphan_clean.html")


def _deny_admin():
    return JsonResponse({"code": 403, "msg": "仅管理员可操作"})


def _user_name(request):
    archive_user = request.session.get("archive_user", {}) or {}
    return archive_user.get("xm") or getattr(request.user, "username", "") or ""


# ==================== 单位下拉 ====================


@login_required
@require_GET
def units_api(request):
    if not _is_admin(request):
        return _deny_admin()
    try:
        return JsonResponse({"code": 0, "data": svc.list_units()})
    except Exception as e:
        logger.exception("读取单位列表失败")
        return JsonResponse({"code": 500, "msg": str(e)})


# ==================== 列表 ====================


@login_required
@require_GET
def list_api(request):
    if not _is_admin(request):
        return _deny_admin()

    def _int(name, default):
        raw = request.GET.get(name, "")
        if raw in ("", None):
            return default
        try:
            return int(raw)
        except (TypeError, ValueError):
            return default

    status = _int("status", svc.STATUS_PENDING)
    unit_id = _int("unit_id", None)
    keyword = (request.GET.get("keyword") or "").strip()
    page_no = max(1, _int("page", 1))
    page_size = min(200, max(10, _int("size", 50)))

    where = ["1=1"]
    params = []
    if status is not None and status >= 0:
        where.append("o.STATUS = ?")
        params.append(status)
    if unit_id:
        where.append(
            "EXISTS (SELECT 1 FROM USERS_DEPARTMENT u WHERE u.RSID = o.RSID "
            "AND u.DEPARTMENTID = ?)"
        )
        params.append(unit_id)
    if keyword:
        where.append(
            "(r.XM LIKE ? OR CONVERT(varchar(20), o.ARCHID) LIKE ? "
            "OR CONVERT(varchar(20), o.RSID) LIKE ? OR r.RYBH LIKE ?)"
        )
        like = "%%%s%%" % keyword
        params.extend([like, like, like, like])
    where_sql = " AND ".join(where)

    conn = _get_conn()
    cursor = conn.cursor()
    try:
        svc.ensure_table(cursor)
        cursor.execute(
            "SELECT COUNT(*) FROM %s o LEFT JOIN RS_INFO r ON r.RSID = o.RSID "
            "WHERE %s" % (svc.TABLE, where_sql),
            params,
        )
        total = int(cursor.fetchone()[0] or 0)

        offset_from = (page_no - 1) * page_size + 1
        offset_to = page_no * page_size
        # ROW_NUMBER 而不是 OFFSET/FETCH：老库版本（2008/2005）也能跑
        cursor.execute(
            """
            WITH q AS (
                SELECT o.ID, o.RSID, o.ARCHID, o.FL, o.PAGE_COUNT, o.TOTAL_BYTES,
                       o.FIRST_UPTIME, o.LAST_UPTIME, o.STATUS, o.OP_USER, o.OP_TIME,
                       o.CLEAN_USER, o.CLEAN_TIME, o.MEMO,
                       r.XM AS NAME, r.RYBH AS RYBH,
                       d.BMMC AS UNIT_NAME,
                       ROW_NUMBER() OVER (ORDER BY o.ID DESC) AS RN
                FROM {table} o
                LEFT JOIN RS_INFO r ON r.RSID = o.RSID
                OUTER APPLY (SELECT TOP 1 DEPARTMENTID FROM USERS_DEPARTMENT
                             WHERE RSID = o.RSID) ud
                LEFT JOIN DEPART d ON d.BM = ud.DEPARTMENTID
                WHERE {where}
            )
            SELECT * FROM q WHERE RN BETWEEN ? AND ? ORDER BY RN
            """.format(table=svc.TABLE, where=where_sql),
            params + [offset_from, offset_to],
        )
        cols = [c[0] for c in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
    except Exception as e:
        logger.exception("孤立件列表查询失败")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        cursor.close()

    # 日期统一成字符串，避免前端拿到 /Date(...)/
    for r in rows:
        for k in ("FIRST_UPTIME", "LAST_UPTIME", "OP_TIME", "CLEAN_TIME"):
            v = r.get(k)
            r[k] = v.strftime("%Y-%m-%d %H:%M:%S") if v else ""
        r["RN"] = int(r.get("RN") or 0)
        r["TOTAL_BYTES"] = int(r.get("TOTAL_BYTES") or 0)
        r["PAGE_COUNT"] = int(r.get("PAGE_COUNT") or 0)

    return JsonResponse(
        {"code": 0, "data": rows, "total": total, "page": page_no, "size": page_size}
    )


# ==================== 图片 ====================


def _read_page_image(orphan_id, image_type, filename=None):
    """从隔离区读一页并解密；文件不存在返回 None"""
    if filename:
        fn = os.path.basename(filename)
        if not fn.lower().endswith(svc.IMG_EXT):
            return None
        path = os.path.join(svc.build_orphan_dir(orphan_id, image_type), fn)
    else:
        files = svc.page_files(orphan_id, image_type)
        if not files:
            return None
        path = os.path.join(svc.build_orphan_dir(orphan_id, image_type), files[0])
    if not os.path.isfile(path):
        return None
    try:
        return decrypt_image_bytes(path)
    except Exception as e:
        logger.warning("孤立件解密失败 %s: %s", path, e)
        return None


@login_required
@require_GET
def thumb_api(request):
    if not _is_admin(request):
        return _deny_admin()
    try:
        orphan_id = int(request.GET.get("id", ""))
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "缺少 id"})

    raw = _read_page_image(orphan_id, "YS")
    if raw is None:
        raw = _read_page_image(orphan_id, "GQ")
    if raw is None:
        return HttpResponse(status=404)
    resp = HttpResponse(raw, content_type="image/jpeg")
    resp["Cache-Control"] = "private, max-age=300"
    return resp


@login_required
@require_GET
def preview_api(request):
    """按件预览：type=YS|GQ，page=第几页（1 起）"""
    if not _is_admin(request):
        return _deny_admin()
    try:
        orphan_id = int(request.GET.get("id", ""))
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "缺少 id"})
    image_type = (request.GET.get("type") or "YS").upper()
    if image_type not in svc.IMAGE_TYPES:
        return JsonResponse({"code": 400, "msg": "type 只能是 YS / GQ"})
    try:
        page_no = max(1, int(request.GET.get("page") or 1))
    except (TypeError, ValueError):
        page_no = 1

    files = svc.page_files(orphan_id, image_type)
    if not files:
        return HttpResponse(status=404)
    if page_no > len(files):
        page_no = len(files)
    raw = _read_page_image(orphan_id, image_type, files[page_no - 1])
    if raw is None:
        return HttpResponse(status=404)
    resp = HttpResponse(raw, content_type="image/jpeg")
    resp["X-Total-Pages"] = str(len(files))
    resp["Cache-Control"] = "private, max-age=300"
    return resp


@login_required
@require_GET
def pages_api(request):
    """某件在隔离区里的页文件清单（给预览翻页用）"""
    if not _is_admin(request):
        return _deny_admin()
    try:
        orphan_id = int(request.GET.get("id", ""))
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "缺少 id"})
    return JsonResponse(
        {
            "code": 0,
            "ys": svc.page_files(orphan_id, "YS"),
            "gq": svc.page_files(orphan_id, "GQ"),
        }
    )


# ==================== 删除 ====================


@login_required
@csrf_exempt
@require_POST
def delete_api(request):
    if not _is_admin(request):
        return _deny_admin()
    import json as _json

    try:
        body = _json.loads(request.body or "{}")
    except (ValueError, TypeError):
        body = {}
    ids = body.get("ids") or []
    if not isinstance(ids, list) or not ids:
        return JsonResponse({"code": 400, "msg": "请选择要删除的孤立件"})

    user = _user_name(request)
    ok_list, fail_list = [], []
    for raw_id in ids:
        try:
            oid = int(raw_id)
        except (TypeError, ValueError):
            fail_list.append({"id": raw_id, "msg": "id 非法"})
            continue
        ok, msg = svc.delete_orphan(oid, user)
        if ok:
            ok_list.append(oid)
        else:
            fail_list.append({"id": oid, "msg": msg})

    return JsonResponse(
        {
            "code": 0 if not fail_list else 1,
            "deleted": len(ok_list),
            "failed": fail_list,
            "msg": "已删除 %d 件" % len(ok_list)
            if not fail_list
            else "已删除 %d 件，%d 件失败" % (len(ok_list), len(fail_list)),
        }
    )
