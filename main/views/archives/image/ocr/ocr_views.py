# myedu/main/views/archives/image/ocr/ocr_views.py
"""
【职责说明】
提供 OCR 模块的基础查询接口、写入接口、PDF 预览。
"""

import os
import re
import json
import logging
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from main.utils.decorators import archive_perm_required
from .ocr_engine import preprocess_and_resize, recognize_p4
from .ocr_regex_matcher import extract_info
from .ocr_writer import (
    batch_write,
    query_dict,
    generate_preview_pdf,
    generate_existing_pdf,
    get_cached_arch_info,
    get_cached_unit_persons,
)

# ★ 增加 IP 获取
from main.middleware import _client_ip

logger = logging.getLogger(__name__)
AUTO_SCAN_DIR = "/mnt/work/AutoScan"


def ok(data=None, msg="success"):
    return JsonResponse({"code": 0, "msg": msg, "data": data})


def fail(msg="error", code=400, data=None):
    return JsonResponse({"code": code, "msg": msg, "data": data})


def _get_channel_dir(channel):
    channel = str(channel or "").strip()
    if not re.match(r"^\d{2}$", channel):
        channel = "01"
    return f"{AUTO_SCAN_DIR}_{channel}"


def _safe_int(value, default=0):
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_join(base_dir, file_name):
    if not file_name:
        raise ValueError("文件名为空")
    if "/" in file_name or "\\" in file_name or ".." in file_name:
        raise ValueError("非法文件名")
    base_real = os.path.realpath(base_dir)
    target = os.path.realpath(os.path.join(base_dir, file_name))
    if not target.startswith(base_real + os.sep):
        raise ValueError("非法文件路径")
    return target


def _is_image_file(name):
    return name.lower().endswith((".jpg", ".jpeg", ".png"))


def db_query(sql, params=None):
    from main.utils import _get_conn

    conn = _get_conn()
    cursor = conn.cursor()
    try:
        cursor.execute(sql, params or [])
        if cursor.description:
            cols = [c[0] for c in cursor.description]
            return [dict(zip(cols, row)) for row in cursor.fetchall()]
        return []
    finally:
        cursor.close()


@login_required
@archive_perm_required
def page(request):
    return render(request, "archives/image/ocr_batch.html")


@login_required
def unit_list_api(request):
    try:
        return ok(db_query("{CALL z_selectname(0, '')}"))
    except Exception:
        return fail("获取单位列表失败", 500)


@login_required
def category_tree_api(request):
    try:
        rows = db_query("SELECT FL, JBBH, FLSM, PID FROM CATETREE ORDER BY PID, FL")
        rows = [{(k or "").lower(): v for k, v in r.items()} for r in rows]
        top = [r for r in rows if r["pid"] == -1]
        children = {}
        for r in rows:
            if r["pid"] is not None and r["pid"] > 0:
                children.setdefault(r["pid"], []).append(r)
        return ok({"top": top, "children": children})
    except Exception:
        return fail("获取分类树失败", 500)


@login_required
def unit_persons_api(request):
    unit_id = _safe_int(request.GET.get("unit_id"))
    if not unit_id:
        return fail("缺少单位ID")
    try:
        return ok(get_cached_unit_persons(unit_id))
    except Exception:
        return fail("获取人员列表失败", 500)


@login_required
def existing_count_api(request):
    rsids, fl, fyear = (
        request.GET.get("rsids", ""),
        request.GET.get("fl", ""),
        request.GET.get("fyear", ""),
    )
    fmonth, fday, ys, cltm = (
        request.GET.get("fmonth", ""),
        request.GET.get("fday", ""),
        request.GET.get("ys", ""),
        request.GET.get("cltm", ""),
    )
    if not all([rsids, fl, fyear, ys]):
        return fail("参数不完整")
    raw_ids = [x.strip() for x in rsids.split(",") if x.strip()]
    id_list = []
    for rsid in raw_ids:
        try:
            id_list.append(int(rsid))
        except (TypeError, ValueError):
            continue
    if not id_list:
        return fail("rsids 非法")
    try:
        person_map = {}
        for i in range(0, len(id_list), 2000):
            chunk = id_list[i : i + 2000]
            placeholders = ",".join(["?"] * len(chunk))
            rows = db_query(
                f"SELECT RSID, XM, IDCARD, CSNY, WORKTIME FROM RS_INFO WHERE RSID IN ({placeholders})",
                chunk,
            )
            for r in rows:
                person_map[str(r["RSID"])] = {
                    "name": r.get("XM") or "",
                    "idcard": r.get("IDCARD") or "",
                    "csny": r.get("CSNY") or "",
                    "worktime": r.get("WORKTIME") or "",
                }
        result = {}
        for rsid in raw_ids:
            try:
                rsid_int = int(rsid)
            except (TypeError, ValueError):
                continue
            arch = get_cached_arch_info(rsid_int, fl, fyear, fmonth, fday, ys, cltm)
            arch["person"] = person_map.get(
                str(rsid), {"name": "", "idcard": "", "csny": "", "worktime": ""}
            )
            result[rsid] = arch
        return ok(result)
    except Exception:
        return fail("获取已有归档信息失败", 500)


@login_required
def detect_structure_api(request):
    scan_dir = _get_channel_dir(request.GET.get("channel", "01"))
    if not os.path.exists(scan_dir):
        return ok(
            {"structure": "empty", "count": 0, "folder_count": 0, "file_count": 0}
        )
    try:
        items = os.listdir(scan_dir)
    except Exception:
        return fail("读取扫描目录失败", 500)
    folders = [i for i in items if os.path.isdir(os.path.join(scan_dir, i))]
    files = [
        i
        for i in os.listdir(scan_dir)
        if os.path.isfile(os.path.join(scan_dir, i)) and _is_image_file(i)
    ]
    if folders and not files:
        structure, count = "folder", len(folders)
    elif files and not folders:
        structure, count = "flat", len(files)
    elif folders and files:
        structure, count = "mixed", len(files) + len(folders)
    else:
        structure, count = "empty", 0
    return ok(
        {
            "structure": structure,
            "count": count,
            "folder_count": len(folders),
            "file_count": len(files),
        }
    )


@login_required
def retry_ocr_api(request):
    file_name, channel = request.GET.get("file", ""), request.GET.get("channel", "01")
    scan_dir = _get_channel_dir(channel)
    try:
        file_path = _safe_join(scan_dir, file_name)
    except ValueError as e:
        return fail(str(e))
    if not os.path.exists(file_path):
        return fail("文件不存在")
    if not _is_image_file(os.path.basename(file_path)):
        return fail("仅支持 jpg/jpeg/png 图片")
    processed = preprocess_and_resize(file_path)
    if processed is None:
        return fail("OCR 引擎或图像读取失败", 500)
    full_text = recognize_p4(processed)
    info = extract_info(full_text)
    return ok(
        {
            "ocr_text": full_text[:500],
            "ocr_name": info.get("name") or "",
            "ocr_csny": info.get("csny") or "",
            "ocr_worktime": info.get("worktime") or "",
            "ocr_idcard": info.get("idcard") or "",
        }
    )


@login_required
def preview_pdf_api(request):
    files_json, rsid, archid, channel = (
        request.GET.get("files", ""),
        request.GET.get("rsid", ""),
        request.GET.get("archid", ""),
        request.GET.get("channel", "01"),
    )
    if rsid and archid:
        fl = request.GET.get("fl", "")
        try:
            rsid_int, archid_int, fl_int = int(rsid), int(archid), int(fl)
        except (ValueError, TypeError):
            return fail("格式错误")
        try:
            pdf_bytes = generate_existing_pdf(rsid_int, fl_int, archid_int)
        except Exception:
            return fail("生成 PDF 失败", 500)
    else:
        try:
            files = json.loads(files_json) if files_json else []
            if not isinstance(files, list):
                raise ValueError()
        except (json.JSONDecodeError, ValueError):
            return fail("files 参数非法")
        scan_dir = _get_channel_dir(channel)
        try:
            for f in files:
                _safe_join(scan_dir, str(f))
        except ValueError as e:
            return fail(str(e))
        try:
            pdf_bytes = generate_preview_pdf(scan_dir, files)
        except Exception:
            return fail("生成 PDF 失败", 500)
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="preview.pdf"'
    return response


@login_required
@csrf_exempt
def single_write_api(request):
    if request.method != "POST":
        return fail("仅支持 POST", 405)
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return fail("请求体非法")

    # ★ 提取操作者
    client_ip = _client_ip(request)
    username = getattr(request.user, "username", "?")

    item, fl, cltm, fyear, fmonth, fday, ys, bz, channel = (
        data.get("item", {}),
        _safe_int(data.get("fl"), 0),
        data.get("cltm", ""),
        _safe_int(data.get("fyear"), 0),
        _safe_int(data.get("fmonth"), 0),
        _safe_int(data.get("fday"), 0),
        _safe_int(data.get("ys"), 0),
        data.get("bz", ""),
        data.get("channel", "01"),
    )
    if not item or not fl:
        return fail("参数不完整")
    if (not ys or not fyear) and not item.get("pdf_meta"):
        # PDF 模式的材料名、形成时间来自文件名，页数由 PDF 自身决定，不需要这两项
        return fail("参数不完整")
    scan_dir = _get_channel_dir(channel)
    files = item.get("files", [])
    if not isinstance(files, list):
        return fail("files 必须是数组")
    try:
        for f in files:
            _safe_join(scan_dir, str(f))
    except ValueError as e:
        return fail(f"非法文件名: {f}")
    item["auto_scan_dir"] = scan_dir
    item["match_by"] = item.get("match_by", "")
    try:
        results = batch_write([item], fl, cltm, fyear, fmonth, fday, ys, bz)
    except Exception as e:
        # ★ 异常日志
        logger.error(
            f"OCR单条写入异常 user={username} ip={client_ip} rsid={item.get('rsid')} err={e}"
        )
        return fail("写入失败", 500)
    if results and results[0]["status"] == "success":
        # ★ 成功日志
        logger.info(
            f"OCR单条写入成功 user={username} ip={client_ip} rsid={item.get('rsid')}"
        )
        return ok({"success": True})
    msg = results[0].get("msg", "写入失败") if results else "未知错误"
    # ★ 业务失败日志
    logger.warning(
        f"OCR单条写入失败 user={username} ip={client_ip} rsid={item.get('rsid')} msg={msg}"
    )
    return fail(msg, 500, {"success": False})


@login_required
@csrf_exempt
def batch_write_api(request):
    if request.method != "POST":
        return fail("仅支持 POST", 405)
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return fail("请求体非法")

    # ★ 提取操作者
    client_ip = _client_ip(request)
    username = getattr(request.user, "username", "?")

    items, fl, cltm, fyear, fmonth, fday, ys, bz, channel = (
        data.get("items", []),
        _safe_int(data.get("fl"), 0),
        data.get("cltm", ""),
        _safe_int(data.get("fyear"), 0),
        _safe_int(data.get("fmonth"), 0),
        _safe_int(data.get("fday"), 0),
        _safe_int(data.get("ys"), 0),
        data.get("bz", ""),
        data.get("channel", "01"),
    )
    if not items or not fl:
        return fail("参数不完整")
    if (not ys or not fyear) and not any(i.get("pdf_meta") for i in items):
        return fail("参数不完整")
    scan_dir = _get_channel_dir(channel)
    for item in items:
        files = item.get("files", [])
        if not isinstance(files, list):
            return fail("files 必须是数组")
        try:
            for f in files:
                _safe_join(scan_dir, str(f))
        except ValueError as e:
            return fail(f"非法文件名: {f}")
    for item in items:
        item["auto_scan_dir"] = scan_dir
        item["match_by"] = item.get("match_by", "")
    try:
        results = batch_write(items, fl, cltm, fyear, fmonth, fday, ys, bz)
    except Exception as e:
        # ★ 异常日志
        logger.error(
            f"OCR批量写入异常 user={username} ip={client_ip} count={len(items)} err={e}"
        )
        return fail("批量写入失败", 500)
    success = [r for r in results if r["status"] == "success"]
    errors = [r for r in results if r["status"] == "error"]

    # ★ 结果日志
    logger.info(
        f"OCR批量写入完成 user={username} ip={client_ip} 成功={len(success)} 失败={len(errors)}"
    )

    return ok(
        {
            "msg": f"成功 {len(success)} 人，失败 {len(errors)} 人",
            "success": len(success),
            "errors": len(errors),
            "data": results,
        }
    )
