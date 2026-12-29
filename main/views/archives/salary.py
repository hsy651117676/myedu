"""
档案人员维护：9-1-1 干部工资变动情况表
this: main/views/archives/salary.py
html: templates/archives/person_salary.html, templates/archives/person_salary_js.html
mssql: YW_GZBD、RS_INFO、Z_GZBZ（存储过程 update_gzxx_ZH / delete_gzxx / Z_gzbzfind）
route: /archives/person-salary/, /archives/api/salary/, /archives/api/salary-save/, /archives/api/salary-delete/, /archives/api/salary-auto/, /archives/api/salary-export/, /archives/api/salary-bzfind/, /archives/api/salary-dcfind/, /archives/api/salary-print/
permission: @archive_perm_required + _rsid_token（写操作）；字典查询只读
note: 工资表增查改 + 推理/重新生成 + 导出 Excel + 打印 PDF
"""

import json
import logging
import os
from contextlib import contextmanager
from io import BytesIO
from urllib.parse import quote

import openpyxl
import pyodbc
import xlrd
from django.conf import settings
from django.contrib.auth.decorators import login_required
from main.cache import redis_cache as cache
from django.http import JsonResponse, HttpResponse, FileResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.views.decorators.csrf import csrf_exempt
from openpyxl.styles import Alignment, Border, Font, Side
from weasyprint import HTML
from xlutils.copy import copy

from main.utils import _get_conn, execute_sql
from main.utils.decorators import archive_perm_required, _is_admin, _rsid_in_perm
from main.utils.token_utils import make_token, parse_token

logger = logging.getLogger(__name__)

SALT = "salary-edit"

# ============ 打印 PDF 缓存 ============
# WeasyPrint 每次写 PDF 都要把中文字体整包解析后做子集嵌入，实测 2.8~3.0s；
# 用"数据指纹"做 key 缓存生成结果，数据一改指纹就变，不会打出旧表。
PRINT_CACHE_TTL = 300  # 秒


def _print_fp(conn, rsid, kind):
    """返回该人员在指定表的轻量数据指纹；取不到指纹则返回 None（不缓存）"""
    if kind == "salary":
        sql = (
            "SELECT ISNULL(BINARY_CHECKSUM(XM, WORKTIME, JOBUNIT, APPOINTTIME, ZW), 0) AS p,"
            " (SELECT COUNT(*) FROM YW_GZBD WHERE RSID=?) AS n,"
            " ISNULL((SELECT CHECKSUM_AGG(BINARY_CHECKSUM(WH, ZXSJ, ZWGZ, ZWJE, JBGZ, JBJE))"
            "         FROM YW_GZBD WHERE RSID=?), 0) AS g"
            " FROM RS_INFO WHERE RSID=?"
        )
    else:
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
        fp = "-".join("" if v is None else str(v) for v in row)
        if kind == "salary":
            # 渲染逻辑版本号：改动 9-1-1 的取值或版式时递增，旧 PDF 缓存自动失效
            fp = "s2-" + fp
        return fp
    except Exception:
        logger.warning("打印指纹计算失败，本次不做缓存 kind=%s rsid=%s", kind, rsid)
        return None


def fmt6(s):
    if s and len(s) >= 6:
        return s[:4] + "." + s[4:6]
    return s or ""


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


@contextmanager
def db():
    """数据库上下文管理器，自动 commit/rollback + 死锁重试"""
    conn = cursor = None
    last_error = None
    for attempt in range(3):
        try:
            conn = _get_conn()
            cursor = conn.cursor()
            yield cursor
            conn.commit()
            return
        except pyodbc.Error as e:
            error_code = e.args[0] if e.args else ""
            if "1205" in str(error_code) and attempt < 2:
                logger.warning(f"db() 死锁，第{attempt + 1}次重试: {e}")
                import time

                time.sleep(0.5 * (attempt + 1))
                last_error = e
                continue
            if conn:
                try:
                    conn.rollback()
                except:
                    pass
            raise
        except Exception as e:
            logger.error(f"DB Error: {e}")
            if conn:
                try:
                    conn.rollback()
                except:
                    pass
            raise
        finally:
            if cursor:
                cursor.close()

    if last_error:
        raise last_error


@login_required
@archive_perm_required
def person_salary_view(request):
    return render(request, "archives/person_salary.html")


@login_required
def salary_dcfind_api(request):
    """字典查询（只读 Z_GZBZ），无需 rsid"""
    lb = request.GET.get("lb", "")
    if not lb:
        return JsonResponse({"code": 400})

    lbs = [x.strip() for x in lb.split(",") if x.strip()]
    result = {}

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        for one_lb in lbs:
            cache_key = f"salary_dcfind_{one_lb}"
            cached = cache.get(cache_key)
            if cached:
                result[one_lb] = cached
                continue
            cursor.execute("SELECT dc FROM Z_GZBZ WHERE lb=?", (one_lb,))
            row = cursor.fetchone()
            val = row[0] if row else ""
            result[one_lb] = val
            cache.set(cache_key, val, 3600)
        cursor.close()
        return JsonResponse({"code": 0, "data": result})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@csrf_exempt
def salary_bzfind_api(request):
    """标准查询（只读 Z_GZBZ 存储过程），无需 rsid"""
    if request.method == "POST":
        try:
            items = json.loads(request.body) if request.body else []
        except:
            items = []

        results = {}
        conn = None
        try:
            conn = _get_conn()
            cursor = conn.cursor()
            for item in items:
                dc = item.get("dc", "")
                sj = item.get("sj", "")
                bz = item.get("bz", "")
                key = f"bz_{dc}_{sj}_{bz}"

                cached = cache.get(key)
                if cached is not None:
                    results[key] = cached
                    continue

                cursor.execute("{CALL Z_gzbzfind(?, ?, ?)}", (dc, sj, bz))
                row = cursor.fetchone()
                val = row[0] if row else 0
                while cursor.nextset():
                    pass
                results[key] = val
                cache.set(key, val, 3600)
            cursor.close()
            return JsonResponse({"code": 0, "data": results})
        except Exception as e:
            return JsonResponse({"code": 500, "msg": str(e)})
        finally:
            if conn:
                conn.close()

    dc = request.GET.get("dc", "")
    sj = request.GET.get("sj", "")
    bz = request.GET.get("bz", "")

    cache_key = f"bz_{dc}_{sj}_{bz}"
    result = cache.get(cache_key)
    if result is not None:
        return JsonResponse({"code": 0, "data": result})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("{CALL Z_gzbzfind(?, ?, ?)}", (dc, sj, bz))
        row = cursor.fetchone()
        while cursor.nextset():
            pass
        result = row[0] if row else 0
        cursor.close()
        cache.set(cache_key, result, 3600)
        return JsonResponse({"code": 0, "data": result})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required(json_response=True)
def salary_data_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    try:
        with db() as c:
            c.execute("{CALL update_gzxx_ZH(?)}", (rsid,))
            cols_new = [col[0] for col in c.description]
            rows_new = [dict(zip(cols_new, r)) for r in c.fetchall()]

            c.execute(
                "SELECT SXH AS 序号, WH AS 变动原因, ZXSJ AS 执行时间, ZWGZ AS 职务档次, ZWJE AS 职务金额, JBGZ AS 级别档次, JBJE AS 级别金额, BZ AS 备注 FROM YW_GZBD WHERE RSID = ? AND SXH <> 0 ORDER BY SXH",
                (rsid,),
            )
            cols_old = [col[0] for col in c.description]
            rows_old = [dict(zip(cols_old, r)) for r in c.fetchall()]

            c.execute(
                "SELECT WH AS 单位及职务, ZXSJ AS 任职时间, ZWGZ AS 职务档次, ZWJE AS 职务金额, JBGZ AS 级别档次, JBJE AS 级别金额 FROM YW_GZBD WHERE RSID = ? AND SXH = 0",
                (rsid,),
            )
            cols_93 = [col[0] for col in c.description]
            rows_93 = [dict(zip(cols_93, r)) for r in c.fetchall()]

        return JsonResponse(
            {
                "code": 0,
                "data": {"newData": rows_new, "oldData": rows_old, "data93": rows_93},
                "_rsid_token": make_token(rsid, salt=SALT),
            }
        )
    except Exception as e:
        logger.error(f"工资查询失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@csrf_exempt
def salary_save_api(request):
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
            wh = row.get("变动原因") or ""
            zxsj = row.get("执行时间") or ""
            zwgz = row.get("职务档次") or ""
            zwje = row.get("职务金额") or ""
            jbgz = row.get("级别档次") or ""
            jbje = row.get("级别金额") or ""
            bz = row.get("备注") or ""

            cursor.execute(
                """
                MERGE YW_GZBD AS t
                USING (VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)) AS s(RSID, sXH, WH, ZXSJ, ZWGZ, ZWJE, JBGZ, JBJE, BZ)
                ON t.RSID = s.RSID AND t.sXH = s.sXH
                WHEN MATCHED THEN UPDATE SET WH=s.WH, ZXSJ=s.ZXSJ, ZWGZ=s.ZWGZ, ZWJE=s.ZWJE, JBGZ=s.JBGZ, JBJE=s.JBJE, BZ=s.BZ
                WHEN NOT MATCHED THEN INSERT (RSID, sXH, WH, ZXSJ, ZWGZ, ZWJE, JBGZ, JBJE, BZ)
                VALUES (s.RSID, s.sXH, s.WH, s.ZXSJ, s.ZWGZ, s.ZWJE, s.JBGZ, s.JBJE, s.BZ);
            """,
                (rsid, sxh, wh, zxsj, zwgz, zwje, jbgz, jbje, bz),
            )

        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "保存成功"})
    except Exception as e:
        logger.error(f"保存失败: {e}")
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
def salary_delete_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err
    try:
        with db() as c:
            c.execute("{CALL delete_gzxx(?)}", (rsid,))
        return JsonResponse({"code": 0, "msg": "删除成功"})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@archive_perm_required(json_response=True)
def salary_auto_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err
    try:
        with db() as c:
            c.execute("{CALL update_gzxx_ZH(?)}", (rsid,))
            cols = [col[0] for col in c.description]
            rows = [dict(zip(cols, r)) for r in c.fetchall()]
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@archive_perm_required(json_response=True)
def salary_export_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    template_path = os.path.join(
        settings.BASE_DIR, "static", "excel_templates", "9_1_1.xlsx"
    )

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT XM, WORKTIME, JOBUNIT, APPOINTTIME, ZW FROM RS_INFO WHERE RSID=?",
            (rsid,),
        )
        p = cursor.fetchone()
        cursor.execute(
            "SELECT WH, ZXSJ, ZWGZ, ZWJE, JBGZ, JBJE FROM YW_GZBD WHERE RSID=? AND sXH=0",
            (rsid,),
        )
        gz93 = cursor.fetchone()
        cursor.execute(
            "SELECT WH, ZXSJ, ZWGZ, ZWJE, JBGZ, JBJE FROM YW_GZBD WHERE RSID=? AND sXH<>0 ORDER BY sXH",
            (rsid,),
        )
        rows = cursor.fetchall()
        cursor.close()

        if not p:
            return JsonResponse({"code": 404})

        wb = openpyxl.load_workbook(template_path)
        ws = wb.active

        merged = list(ws.merged_cells.ranges)
        for mr in merged:
            ws.unmerge_cells(str(mr))

        def safe_set(r, c, v):
            ws.cell(row=r, column=c).value = v

        safe_set(3, 2, p[0] or "")
        safe_set(3, 6, p[1])
        safe_set(4, 2, p[2] or "")
        safe_set(5, 3, p[2] or "")
        safe_set(6, 3, fmt6(p[3]))
        safe_set(6, 7, fmt6(p[3]))

        if gz93:
            safe_set(10, 1, gz93[0] or "")
            safe_set(10, 4, gz93[1] or "")
            safe_set(10, 5, gz93[2] or "")
            safe_set(10, 6, gz93[3] or "")
            safe_set(10, 7, gz93[4] or "")
            safe_set(10, 8, gz93[5] or "")

        for i, rd in enumerate(rows):
            r = 14 + i if i < 18 else 36 + (i - 18)
            if r > 61:
                break
            safe_set(r, 2, rd[0] if rd[0] else "")
            safe_set(r, 4, rd[1] if rd[1] else "")
            safe_set(r, 5, rd[2] if rd[2] else "")
            safe_set(r, 6, rd[3] if rd[3] else "")
            safe_set(r, 7, rd[4] if rd[4] else "")
            safe_set(r, 8, rd[5] if rd[5] else "")

        for mr in merged:
            ws.merge_cells(str(mr))

        fn = f"{p[0]}_9-1-1_干部工资变动情况表.xlsx"

        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)

        encoded_fn = quote(fn.encode("utf-8"))
        response = HttpResponse(
            buf,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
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


@login_required
@archive_perm_required(json_response=True)
def salary_print_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    cache_key = None
    conn = None
    try:
        conn = _get_conn()
        fp = _print_fp(conn, rsid, "salary")
        if fp:
            cache_key = f"print:salary:{rsid}:{fp}"
            try:
                cached = cache.get(cache_key)
            except Exception:
                cached = None
            if cached:
                resp = HttpResponse(cached, content_type="application/pdf")
                resp["X-Print-Cache"] = "HIT"
                return resp

        cursor = conn.cursor()
        cursor.execute(
            "SELECT XM, WORKTIME, JOBUNIT, APPOINTTIME, ZW FROM RS_INFO WHERE RSID=?",
            (rsid,),
        )
        p = cursor.fetchone()
        if not p:
            return HttpResponse("人员不存在", status=404)

        cursor.execute(
            "SELECT WH, ZXSJ, ZWGZ, ZWJE, JBGZ, JBJE FROM YW_GZBD WHERE RSID=? AND sXH=0",
            (rsid,),
        )
        gz93 = cursor.fetchone()
        cursor.execute(
            "SELECT WH, ZXSJ, ZWGZ, ZWJE, JBGZ, JBJE FROM YW_GZBD WHERE RSID=? AND sXH<>0 ORDER BY sXH",
            (rsid,),
        )
        rows = cursor.fetchall()
        cursor.close()

        xm = p[0] or ""
        worktime = fmt6(p[1]) if p[1] else ""
        jobunit = p[2] or ""
        appoint = _fmt_ym(p[3])
        zw = p[4] or ""

        def _pack(rd):
            return {
                "cause": rd[0] or "",
                "exec_time": _fmt_ym(rd[1]),
                "zwdj": "" if rd[2] is None else rd[2],
                "zwje": "" if rd[3] is None else rd[3],
                "jbdj": "" if rd[4] is None else rd[4],
                "jbje": "" if rd[5] is None else rd[5],
            }

        packed = [_pack(r) for r in rows]
        # 1993 年工资改革情况：只在存在 SXH=0 的专门记录时才填。
        # 约定与页面/Excel 导出一致：WH → 单位及职务，ZXSJ → 任职时间。
        # 不能拿 RS_INFO.JOBUNIT / WORKTIME 兜底 —— 那样这一块对所有人都会显示有值。
        if gz93:
            gz93_ctx = {
                "unit": gz93[0] or "",
                "date": _fmt_ym(gz93[1]),
                "zwdj": "" if gz93[2] is None else gz93[2],
                "zwje": "" if gz93[3] is None else gz93[3],
                "jbdj": "" if gz93[4] is None else gz93[4],
                "jbje": "" if gz93[5] is None else gz93[5],
            }
        else:
            gz93_ctx = {
                "unit": "",
                "date": "",
                "zwdj": "",
                "zwje": "",
                "jbdj": "",
                "jbje": "",
            }
        rows1 = packed[:18]
        rows2 = packed[18:]

        # 竖排标签"历年工资变动情况"按行分摊（rowspan 单元格会被 WeasyPrint 撑高末行）
        vchars = "历年工资变动情况"

        def _vseq(total):
            """把"历年工资变动情况"均分到 total 行里，每行最多一个字"""
            seq = [""] * total
            n = len(vchars)
            for idx in range(n):
                pos = int(idx * total / n)
                if pos < total:
                    seq[pos] = vchars[idx]
            return seq

        vs1 = _vseq(18)
        vs2 = _vseq(26)
        for i, item in enumerate(rows1):
            item["v"] = vs1[i] if i < len(vs1) else ""
        for i, item in enumerate(rows2):
            item["v"] = vs2[i] if i < len(vs2) else ""
        blanks1 = [{"v": vs1[len(rows1) + j]} for j in range(max(0, 18 - len(rows1)))]
        blanks2 = [{"v": vs2[len(rows2) + j]} for j in range(max(0, 26 - len(rows2)))]
        if len(rows2) > 26:
            # 不截断数据：续页会自动分页，只是续页表头不重复
            logger.warning(
                "工资变动条目超过 44 行(%s)，续页自动加页 rsid=%s", len(packed), rsid
            )

        ctx = {
            "xm": xm,
            "worktime": worktime,
            "jobunit": jobunit,
            "zw": zw,
            "appoint": appoint,
            "gz93": gz93_ctx,
            "rows1": rows1,
            "rows2": rows2,
            "blank1": blanks1,
            "blank2": blanks2,
        }
    except Exception as e:
        logger.exception("工资表打印取数失败 rsid=%s", rsid)
        return HttpResponse(str(e), status=500)
    finally:
        if conn:
            conn.close()

    try:
        html = render_to_string("archives/print/salary_9_1_1.html", ctx)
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
        logger.exception("工资表 PDF 生成失败 rsid=%s", rsid)
        return HttpResponse(f"PDF 生成失败：{e}", status=500)
