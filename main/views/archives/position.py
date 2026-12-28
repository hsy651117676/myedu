"""
档案人员维护：9-2-1 职务变动登记表
this: main/views/archives/position.py
html: templates/archives/person_position.html, templates/archives/person_position_js.html
mssql: YW_ZWBD、RS_INFO
route: /archives/person-position/, /archives/api/position/, /archives/api/position-save/, /archives/api/position-export/
permission: @archive_perm_required + _rsid_token（防篡改 rsid）
note: 职务变动增查改 + 导出 Excel
"""

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings
import json
import logging
import os
from io import BytesIO
import xlrd
from xlutils.copy import copy
from urllib.parse import quote
import openpyxl
from main.cache import redis_cache as cache
from main.utils import _get_conn
from main.utils.decorators import archive_perm_required, _is_admin, _rsid_in_perm
from main.utils.token_utils import make_token, parse_token
from django.http import JsonResponse, HttpResponse
from django.template.loader import render_to_string
from weasyprint import HTML

logger = logging.getLogger(__name__)

SALT = "position-edit"

PRINT_CACHE_TTL = 300  # 秒


def _print_fp(conn, rsid):
    """9-2-1 数据指纹（人员基本信息 + 职务变动行）；取不到则不缓存"""
    sql = (
        "SELECT ISNULL(BINARY_CHECKSUM(XM, XB, CSNY, JG), 0) AS p,"
        " (SELECT COUNT(*) FROM YW_ZWBD WHERE RSID=?) AS n,"
        " ISNULL((SELECT CHECKSUM_AGG(BINARY_CHECKSUM(RZSJ, MZSJ, BMmc, ZW, rzwh))"
        "         FROM YW_ZWBD WHERE RSID=?), 0) AS g"
        " FROM RS_INFO WHERE RSID=?"
    )
    try:
        cur = conn.cursor()
        cur.execute(sql, (rsid, rsid, rsid))
        row = cur.fetchone()
        cur.close()
        if not row:
            return None
        return "-".join("" if v is None else str(v) for v in row)
    except Exception:
        logger.warning("职务变动打印指纹计算失败 rsid=%s", rsid)
        return None


def _fmt_ym(v):
    """年月值统一显示为 YYYY.MM：兼容 201909 / '2019-09' / 已带点的原值"""
    if v is None:
        return ""
    s = str(v).strip()
    digits = s.replace("-", "").replace("/", "").replace(".", "")
    if len(digits) >= 6 and digits[:6].isdigit():
        return digits[:4] + "." + digits[4:6]
    return s


def _parse_rsid_or_403(request, raw_rsid):
    try:
        rsid = int(raw_rsid)
    except (ValueError, TypeError):
        return None, JsonResponse({"code": 400, "msg": "rsid 格式错误"})

    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid, archive_user):
            return None, JsonResponse({"code": 403, "msg": "无权限"})

    return rsid, None


@login_required
@archive_perm_required
def person_position_view(request):
    return render(request, "archives/person_position.html")


@login_required
@archive_perm_required(json_response=True)
def position_data_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT sXH AS 序号, RZSJ AS 任职时间, MZSJ AS 免职时间,
                   BMmc AS 部门, ZW AS 职务, rzwh AS 批准文电号
            FROM YW_ZWBD WHERE RSID=? ORDER BY sXH
        """,
            (rsid,),
        )
        cols = [col[0] for col in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
        cursor.close()

        return JsonResponse(
            {
                "code": 0,
                "data": rows,
                "_rsid_token": make_token(rsid, salt=SALT),
            }
        )
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required(json_response=True)
def position_print_api(request):
    """9-2-1 打印：服务端渲染 HTML 模板 → PDF（版式对齐 Excel 模板，A4 纵向）"""
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    cache_key = None
    conn = None
    try:
        conn = _get_conn()
        fp = _print_fp(conn, rsid)
        if fp:
            cache_key = f"print:position:{rsid}:{fp}"
            try:
                cached = cache.get(cache_key)
            except Exception:
                cached = None
            if cached:
                resp = HttpResponse(cached, content_type="application/pdf")
                resp["X-Print-Cache"] = "HIT"
                return resp

        cursor = conn.cursor()
        cursor.execute("SELECT XM, XB, CSNY, JG FROM RS_INFO WHERE RSID=?", (rsid,))
        p = cursor.fetchone()
        if not p:
            return HttpResponse("人员不存在", status=404)

        cursor.execute(
            "SELECT RZSJ, MZSJ, BMmc, ZW, rzwh FROM YW_ZWBD WHERE RSID=? ORDER BY sXH",
            (rsid,),
        )
        rows = [
            {
                "rzsj": _fmt_ym(r[0]),
                "mzsj": _fmt_ym(r[1]),
                "bm": r[2] or "",
                "zw": r[3] or "",
                "rzwh": r[4] or "",
            }
            for r in cursor.fetchall()
        ]
        cursor.close()

        if len(rows) > 18:
            # 不截断：表头自动重复到第 2 页
            logger.warning(
                "职务变动条目超过 18 行(%s)，已自动分页 rsid=%s", len(rows), rsid
            )

        ctx = {
            "xm": p[0] or "",
            "xb": p[1] or "",
            "csny": _fmt_ym(p[2]),
            "jg": p[3] or "",
            "rows": rows,
            "blanks": range(max(0, 18 - len(rows))),
        }
    except Exception as e:
        logger.exception("职务变动表打印取数失败 rsid=%s", rsid)
        return HttpResponse(str(e), status=500)
    finally:
        if conn:
            conn.close()

    try:
        html = render_to_string("archives/print/position_9_2_1.html", ctx)
        buf = BytesIO()
        HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf(buf)
        data = buf.getvalue()
        if cache_key:
            try:
                cache.set(cache_key, data, PRINT_CACHE_TTL)
            except Exception:
                pass
        resp = HttpResponse(data, content_type="application/pdf")
        resp["X-Print-Cache"] = "MISS"
        return resp
    except Exception as e:
        logger.exception("职务变动表 PDF 生成失败 rsid=%s", rsid)
        return HttpResponse(f"PDF 生成失败：{e}", status=500)


@login_required
@csrf_exempt
def position_save_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except:
        return JsonResponse({"code": 400})

    rsid_str = parse_token(data.get("_rsid_token"), salt=SALT)
    if rsid_str is None:
        return JsonResponse({"code": 403, "msg": "令牌无效或已过期"})
    rsid = int(rsid_str)

    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid, archive_user):
            return JsonResponse({"code": 403, "msg": "无权限"})

    rows = data.get("rows", [])
    if not rows:
        return JsonResponse({"code": 400, "msg": "无数据"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        # 逐行参数化 MERGE（防 SQL 注入）
        for row in rows:
            try:
                sxh = int(row.get("序号", 0))
            except (ValueError, TypeError):
                sxh = 0

            # ★ 修复 8152：按照 YW_ZWBD 真实列宽强制截断
            rzsj = str(row.get("任职时间") or "")[:10]
            mzsj = str(row.get("免职时间") or "")[:10]
            bm = str(row.get("部门") or "")[:140]
            zw = str(row.get("职务") or "")[:100]
            rzwh = str(row.get("批准文电号") or "")[:50]

            cursor.execute(
                """
                MERGE YW_ZWBD AS t
                USING (VALUES (?, ?, ?, ?, ?, ?, ?)) AS s(RSID, sXH, RZSJ, MZSJ, BMmc, ZW, rzwh)
                ON t.RSID = s.RSID AND t.sXH = s.sXH
                WHEN MATCHED THEN UPDATE SET RZSJ=s.RZSJ, MZSJ=s.MZSJ, BMmc=s.BMmc, ZW=s.ZW, rzwh=s.rzwh
                WHEN NOT MATCHED THEN INSERT (RSID, sXH, RZSJ, MZSJ, BMmc, ZW, rzwh)
                VALUES (s.RSID, s.sXH, s.RZSJ, s.MZSJ, s.BMmc, s.ZW, s.rzwh);
            """,
                (rsid, sxh, rzsj, mzsj, bm, zw, rzwh),
            )

        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "保存成功"})
    except Exception as e:
        logger.error(f"职务保存失败: {e}")
        if conn:
            try:
                conn.rollback()
            except:
                pass
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            try:
                conn.close()
            except:
                pass


@login_required
@archive_perm_required(json_response=True)
def position_export_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    template_path = os.path.join(
        settings.BASE_DIR, "static", "excel_templates", "9_2_1.xlsx"
    )

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT XM, XB, CSNY, JG FROM RS_INFO WHERE RSID=?", (rsid,))
        person = cursor.fetchone()
        cursor.execute(
            "SELECT RZSJ, MZSJ, BMmc, ZW, RZWH FROM YW_ZWBD WHERE RSID=? ORDER BY SXH",
            (rsid,),
        )
        rows = cursor.fetchall()
        cursor.close()

        if not person:
            return JsonResponse({"code": 404})

        wb = openpyxl.load_workbook(template_path)
        ws = wb.active

        merged = list(ws.merged_cells.ranges)
        for mr in merged:
            ws.unmerge_cells(str(mr))

        ws.cell(row=2, column=2).value = person[0] or ""
        ws.cell(row=2, column=5).value = person[1] or ""
        ws.cell(row=2, column=7).value = person[2] or ""
        ws.cell(row=2, column=11).value = person[3] or ""

        for i, row in enumerate(rows):
            r = i + 4
            ws.cell(row=r, column=1).value = row[0] or ""
            ws.cell(row=r, column=2).value = row[1] or ""
            ws.cell(row=r, column=3).value = row[2] or ""
            ws.cell(row=r, column=7).value = row[3] or ""
            ws.cell(row=r, column=10).value = row[4] or ""

        for mr in merged:
            ws.merge_cells(str(mr))

        fn = f"{person[0]}_{rsid}_9-2-1.xlsx"
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        response = HttpResponse(
            buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        encoded_fn = quote(fn.encode("utf-8"))
        response["Content-Disposition"] = (
            f"attachment; filename=\"{encoded_fn}\"; filename*=UTF-8''{encoded_fn}"
        )
        return response
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            try:
                conn.close()
            except:
                pass
