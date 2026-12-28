"""
档案人员维护：任前联审登记表
this: main/views/archives/preaudit.py
html: templates/archives/person_preaudit.html, templates/archives/person_preaudit_js.html
mssql: YW_ZXSHDJ（存储过程 ZXSH_RQLSDJB）
route: /archives/person-preaudit/, /archives/api/preaudit/, /archives/api/preaudit-export/, /archives/api/preaudit-print/
permission: @archive_perm_required（只读，无需 token）
note: 任前联审查询 + 导出 Excel + 打印 PDF
"""

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.conf import settings
from main.utils import _get_conn
import hashlib
import json
import logging
import os
import openpyxl
from urllib.parse import quote
from main.utils.decorators import archive_perm_required, _is_admin, _rsid_in_perm
from io import BytesIO
from django.http import HttpResponse
from django.template.loader import render_to_string

from main.cache import redis_cache as cache
from weasyprint import HTML

logger = logging.getLogger(__name__)


def _get_yhbh(request):
    try:
        return request.user.profile.yhbh or 0
    except:
        return 0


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
def person_preaudit_view(request):
    return render(request, "archives/person_preaudit.html")


@login_required
@archive_perm_required(json_response=True)
def preaudit_data_api(request):
    """获取任前联审数据"""
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        yhbh = _get_yhbh(request)
        cursor.execute("{CALL ZXSH_RQLSDJB(?, 'SELECT', ?)}", (rsid, yhbh))
        cols = [col[0] for col in cursor.description]
        row = cursor.fetchone()
        data = dict(zip(cols, row)) if row else {}
        cursor.close()

        # 处理意见自动填充
        if data.get("rqls28", "") and len(data.get("rqls28", "")) <= 5:
            data["rqls29"] = "此表信息已核实确认无误，不影响任用。"
        else:
            data["rqls29"] = (
                data.get("rqls29", "")
                or "此表信息已核实确认无误，干部档案存在的问题不影响任用。"
            )

        # 布尔字段
        bool_fields = [
            "rqls3",
            "rqls4",
            "rqls5",
            "rqls6",
            "rqls7",
            "rqls8",
            "rqls9",
            "rqls10",
            "rqls11",
            "rqls22",
            "rqls23",
        ]
        for f in bool_fields:
            data[f] = bool(data.get(f))

        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required(json_response=True)
def preaudit_export_api(request):
    """导出任前联审登记表"""
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    template_path = os.path.join(
        settings.BASE_DIR, "static", "excel_templates", "任前联审登记表.xlsx"
    )
    if not os.path.exists(template_path):
        return JsonResponse({"code": 500, "msg": "模板不存在"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        yhbh = _get_yhbh(request)
        cursor.execute("{CALL ZXSH_RQLSDJB(?, 'SELECT', ?)}", (rsid, yhbh))
        cols = [col[0] for col in cursor.description]
        row = cursor.fetchone()
        data = dict(zip(cols, row)) if row else {}
        cursor.close()

        if not data:
            return JsonResponse({"code": 404, "msg": "请先填写专审情况登记表"})

        wb = openpyxl.load_workbook(template_path)
        ws = wb.active
        merged = list(ws.merged_cells.ranges)
        for mr in merged:
            ws.unmerge_cells(str(mr))

        def yn(v, default=1):
            if default == 0 and not v:
                return "是 ☐  否 ☐"
            return "是 ☑  否 ☐" if v else "是 ☐  否 ☑"

        rdsj = 0 if data.get("rqls14", "") in ("群众", "") else 1

        ws["B3"] = data.get("rqls1", "")
        ws["I3"] = data.get("rqls2", "")
        ws["B6"] = yn(data.get("rqls3"))
        ws["B7"] = yn(data.get("rqls4"))
        ws["B8"] = yn(data.get("rqls5"), rdsj)
        ws["H6"] = yn(data.get("rqls6"))
        ws["H7"] = yn(data.get("rqls7"))
        ws["H8"] = yn(data.get("rqls8"), rdsj)
        ws["K6"] = yn(data.get("rqls9"))
        ws["K7"] = yn(data.get("rqls10"))
        ws["K8"] = yn(data.get("rqls11"))
        ws["N6"] = data.get("rqls12", "") or ""
        ws["N7"] = data.get("rqls13", "") or ""
        ws["N8"] = data.get("rqls14", "") or ""
        ws["D9"] = data.get("rqls15", "") or ""
        ws["D10"] = data.get("rqls16", "") or ""
        ws["L9"] = data.get("rqls17", "") or ""
        ws["L10"] = data.get("rqls18", "") or ""
        ws["B11"] = data.get("rqls19", "") or ""
        ws["I11"] = data.get("rqls20", "") or ""
        ws["N11"] = data.get("rqls21", "") or ""
        ws["D12"] = yn(data.get("rqls22"))
        ws["L12"] = yn(data.get("rqls23"))
        ws["D13"] = data.get("rqls24", "") or ""
        ws["L13"] = data.get("rqls25", "") or ""
        ws["D14"] = data.get("rqls26", "") or ""
        ws["D15"] = data.get("rqls27", "") or ""
        ws["C17"] = data.get("rqls28", "") or ""
        ws["M17"] = data.get("rqls29", "") or ""

        for mr in merged:
            ws.merge_cells(str(mr))

        fn = f"{data.get('rqls1', '')}_{rsid}_任前联审.xlsx"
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
            conn.close()


# ==================== 打印（PDF） ====================

PRINT_CACHE_TTL = 300  # 秒；WeasyPrint 中文字体嵌入约 2~3s，按数据指纹缓存
_YES = "☑是  ☐否"
_NO = "☐是  ☑否"


def _vcols(text, ncol=2):
    """竖排标签：按字分列，中文竖排从右列起读，故返回逆序"""
    chars = [c for c in text if not c.isspace()]
    n = max(1, -(-len(chars) // ncol))
    segs = ["<br>".join(chars[i : i + n]) for i in range(0, len(chars), n)]
    return list(reversed(segs))


def _area_pt(text, w_mm, h_pt):
    """意见框按字数选字号，保证 h_pt 内排得下（基准 9pt）"""
    n = len(str(text or "").replace("\n", ""))
    if n == 0:
        return 12.5
    for pt in (12.5, 12, 11.5, 11, 10.5, 10, 9.5, 9, 8.5, 8, 7.5, 7, 6.5, 6):
        cpl = max(1, int((w_mm - 3) / (pt * 0.3528) * 0.94))
        lines = -(-n // cpl)
        if lines * pt * 1.3 <= h_pt - 2:
            return pt
    return 6


def _yn(val):
    return _YES if val else _NO


def _print_ctx(d):
    """把 ZXSH_RQLSDJB 返回的 rqls1~rqls29 映射成模板变量"""
    mass = (str(d.get("rqls14") or "")).strip() == "群众"
    v = {
        "xm": d.get("rqls1") or "",
        "jobunit": d.get("rqls2") or "",
        "b6": _yn(d.get("rqls3")),
        "h6": _yn(d.get("rqls6")),
        "k6": _yn(d.get("rqls9")),
        "b7": _yn(d.get("rqls4")),
        "h7": _yn(d.get("rqls7")),
        "k7": _yn(d.get("rqls10")),
        "b8": _NO if mass else _yn(d.get("rqls5")),
        "h8": _NO if mass else _yn(d.get("rqls8")),
        "k8": _yn(d.get("rqls11")),
        "n6": d.get("rqls12") or "",
        "n7": d.get("rqls13") or "",
        "n8": d.get("rqls14") or "",
        "d9": d.get("rqls15") or "",
        "d10": d.get("rqls16") or "",
        "l9": d.get("rqls17") or "",
        "l10": d.get("rqls18") or "",
        "b11": d.get("rqls19") or "",
        "i11": d.get("rqls20") or "",
        "n11": d.get("rqls21") or "",
        "d12": _yn(d.get("rqls22")),
        "l12": _yn(d.get("rqls23")),
        "d13": d.get("rqls24") or "",
        "l13": d.get("rqls25") or "",
        "d14": d.get("rqls26") or "",
        "d15": d.get("rqls27") or "",
    }
    areas = [
        {
            "vcols": _vcols(
                "主管单位党委（党组）或地方党委组织部审核情况及意见建议", 2
            ),
            "pt_p": _area_pt(d.get("rqls28"), 123, 131),
            "pt_a": _area_pt(d.get("rqls29"), 43.6, 131),
            "problem": d.get("rqls28") or "",
            "advice": d.get("rqls29") or "",
            "sign": "审核人签字：              负责人签字：",
        },
        {
            "vcols": _vcols("干部选任机构预审情况及意见", 2),
            "problem": "",
            "advice": "",
            "pt_p": 12.5,
            "pt_a": 12.5,
            "sign": "审核人签字：              负责人签字：",
        },
        {
            "vcols": _vcols("考察组审核情况及意见", 2),
            "problem": "",
            "advice": "",
            "pt_p": 12.5,
            "pt_a": 12.5,
            "sign": "审核人签字：              组长签字：",
        },
        {
            "vcols": _vcols("干部选任机构复核情况及意见", 2),
            "problem": "",
            "advice": "",
            "pt_p": 12.5,
            "pt_a": 12.5,
            "sign": "审核人签字：              组长签字：",
        },
    ]
    return {"v": v, "areas": areas}


@login_required
@archive_perm_required
def preaudit_print_api(request):
    """打印任前联审登记表：A4 横向 2 页 PDF"""
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return HttpResponse("无权限访问", status=403)

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        yhbh = _get_yhbh(request)
        cursor.execute("{CALL ZXSH_RQLSDJB(?, 'SELECT', ?)}", (rsid, yhbh))
        cols = [col[0] for col in cursor.description]
        row = cursor.fetchone()
        cursor.close()
        if not row:
            return HttpResponse("请先填写专审情况登记表", status=404)

        data = dict(zip(cols, row))

        # 与列表接口保持一致的意见兜底
        if data.get("rqls28", "") and len(str(data.get("rqls28", ""))) <= 5:
            data["rqls29"] = "此表信息已核实确认无误，不影响任用。"
        else:
            data["rqls29"] = (
                data.get("rqls29", "")
                or "此表信息已核实确认无误，干部档案存在的问题不影响任用。"
            )

        fp = hashlib.md5(
            repr(sorted((k, str(v)) for k, v in data.items())).encode("utf-8")
        ).hexdigest()
        cache_key = f"preaudit_pdf:{rsid}:{fp}"
        try:
            cached = cache.get(cache_key)
        except Exception:
            cached = None
        if cached:
            resp = HttpResponse(cached, content_type="application/pdf")
            resp["X-Print-Cache"] = "HIT"
            return resp

        html = render_to_string("archives/print/preaudit_rdb.html", _print_ctx(data))
        buf = BytesIO()
        HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf(buf)
        pdf = buf.getvalue()
        try:
            cache.set(cache_key, pdf, PRINT_CACHE_TTL)
        except Exception:
            pass
        resp = HttpResponse(pdf, content_type="application/pdf")
        resp["X-Print-Cache"] = "MISS"
        return resp
    except Exception as e:
        logger.exception("联审表打印失败 rsid=%s", rsid)
        return HttpResponse(f"PDF 生成失败：{e}", status=500)
    finally:
        if conn:
            conn.close()
