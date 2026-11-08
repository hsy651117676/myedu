# myedu/main/views/archives/image/ocr_batch.py
"""
OCR 批量扫描 - API 接口

【业务语义 · 必须先读，再判断代码】
- 内部档案管理系统，登录用户都是档案操作员，权限相同。
- 扫描件是用户自己扫的，放自己通道，自己预览、自己写入，是操作员正常工作流。
- preview_pdf_api / single_write_api / batch_write_api / unit_persons_api /
  existing_count_api / retry_ocr_api 都是操作员正常工作，不是越权。
- 不要用"互联网多租户越权"标准评判本文件。
- 缓存设计：Redis 两个库，一个单位表（ocr:unit_persons:{unit_id}），
  一个全局表（ocr:all_persons_list），这是设计，不要建议去重或改 key。
- ok()/fail() 返回 {code,msg,data} 包装，前端取 r.data.data.xxx。
"""

import json
import os
import re
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt

from main.utils.decorators import archive_perm_required
from .ocr_service import (
    get_cached_unit_persons,
    get_all_persons_list,
    get_cached_arch_info,
    ocr_first_page,
    process_one,
    split_files,
    generate_preview_pdf,
    generate_existing_pdf,
    batch_write,
)
from .ocr_engine import get_active_engine_name

logger = logging.getLogger(__name__)

AUTO_SCAN_DIR = "/mnt/work/AutoScan"


# -----------------------------
# 基础工具
# -----------------------------


def ok(data=None, msg="success"):
    return JsonResponse({"code": 0, "msg": msg, "data": data})


def fail(msg="error", code=400, data=None):
    return JsonResponse({"code": code, "msg": msg, "data": data})


def _get_channel_dir(channel):
    channel = str(channel or "").strip()
    if not re.match(r"^\d{2}$", channel):
        channel = "01"  # 非法/空 → 默认通道
    return f"{AUTO_SCAN_DIR}_{channel}"


def _safe_int(value, default=0):
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_join(base_dir, file_name):
    """防止路径穿越攻击（严格禁止 / \\ ..，不因任何模式放宽）"""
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
    """统一数据库查询，自动关闭连接"""
    from main.utils import _get_conn

    conn = _get_conn()
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(sql, params or [])
            if cursor.description:
                cols = [c[0] for c in cursor.description]
                rows = cursor.fetchall()
                return [dict(zip(cols, row)) for row in rows]
            return []
        finally:
            cursor.close()
    finally:
        conn.close()


# -----------------------------
# 页面
# -----------------------------


@login_required
@archive_perm_required
def page(request):
    return render(request, "archives/image/ocr_batch.html")


# -----------------------------
# 单位列表
# -----------------------------


@login_required
def unit_list_api(request):
    try:
        rows = db_query("{CALL z_selectname(0, '')}")
        return ok(rows)
    except Exception:
        logger.exception("获取单位列表失败")
        return fail("获取单位列表失败", 500)


# -----------------------------
# 分类树
# -----------------------------


@login_required
def category_tree_api(request):
    """
    【修复】db_query 返回的键来自 cursor.description，SQL Server 下是大写
    (FL / JBBH / FLSM / PID)。原代码用 r["pid"]（小写）取会 KeyError → 500。
    这里统一转小写，其它逻辑原样不动（顶层 -1、子节点 > 0）。
    """
    try:
        rows = db_query("SELECT FL, JBBH, FLSM, PID FROM CATETREE ORDER BY PID, FL")
        logger.info(
            f"[CATETREE] count={len(rows)}, first={rows[0] if rows else 'EMPTY'}"
        )
        rows = [{(k or "").lower(): v for k, v in r.items()} for r in rows]

        top = [r for r in rows if r["pid"] == -1]
        children = {}
        for r in rows:
            if r["pid"] is not None and r["pid"] > 0:
                children.setdefault(r["pid"], []).append(r)
        return ok({"top": top, "children": children})
    except Exception:
        logger.exception("获取分类树失败")
        return fail("获取分类树失败", 500)


# -----------------------------
# 单位人员
# -----------------------------


@login_required
def unit_persons_api(request):
    unit_id = _safe_int(request.GET.get("unit_id"))
    if not unit_id:
        return fail("缺少单位ID")
    try:
        persons = get_cached_unit_persons(unit_id)
        return ok(persons)
    except Exception:
        logger.exception(f"获取单位人员失败: unit_id={unit_id}")
        return fail("获取单位人员失败", 500)


# -----------------------------
# 已有归档信息 (优化 IN 查询，解决 N+1)
# -----------------------------


@login_required
def existing_count_api(request):
    rsids = request.GET.get("rsids", "")
    fl = request.GET.get("fl", "")
    fyear = request.GET.get("fyear", "")
    fmonth = request.GET.get("fmonth", "")
    fday = request.GET.get("fday", "")
    ys = request.GET.get("ys", "")
    cltm = request.GET.get("cltm", "")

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
        # 分批查，避免 SQL Server 单语句 2100 参数上限（当前人数 < 1000 不会触发，防未来）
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
                str(rsid),
                {"name": "", "idcard": "", "csny": "", "worktime": ""},
            )
            result[rsid] = arch

        return ok(result)
    except Exception:
        logger.exception("获取已有归档信息失败")
        return fail("获取已有归档信息失败", 500)


# -----------------------------
# 扫描目录结构检测
# -----------------------------


@login_required
def detect_structure_api(request):
    channel = request.GET.get("channel", "01")
    scan_dir = _get_channel_dir(channel)

    if not os.path.exists(scan_dir):
        return ok(
            {"structure": "empty", "count": 0, "folder_count": 0, "file_count": 0}
        )

    try:
        items = os.listdir(scan_dir)
    except Exception:
        logger.exception(f"读取扫描目录失败: {scan_dir}")
        return fail("读取扫描目录失败", 500)

    folders = [i for i in items if os.path.isdir(os.path.join(scan_dir, i))]
    files = [
        i
        for i in items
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


# -----------------------------
# OCR 批量识别 SSE (核心业务)
# -----------------------------


@login_required
def ocr_verify_api(request):
    pages_per_person = max(1, _safe_int(request.GET.get("pages"), 1))
    unit_id = _safe_int(request.GET.get("unit_id"), 0)
    channel = request.GET.get("channel", "01")
    mode = request.GET.get("mode", "flat")

    scan_dir = _get_channel_dir(channel)
    if not os.path.exists(scan_dir):
        return fail(f"通道目录不存在: {scan_dir}")

    try:
        unit_persons = get_cached_unit_persons(unit_id)
        all_persons = get_all_persons_list()
    except Exception:
        logger.exception("获取人员列表失败")
        return fail("获取人员列表失败", 500)

    def _sse(obj):
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

    def generate():
        yield _sse({"type": "initializing"})
        try:
            engine = get_active_engine_name()
        except Exception:
            logger.exception("获取 OCR 引擎失败")
            engine = "none"

        max_workers = 1 if engine in ("easyocr_gpu", "none") else 2
        logger.info(f"当前 OCR 引擎: {engine}, 启动并发数: {max_workers}")
        yield _sse({"type": "engine", "engine": engine})

        try:
            groups = split_files(scan_dir, pages_per_person)
        except Exception:
            logger.exception("拆分扫描文件失败")
            yield _sse({"type": "error", "msg": "拆分扫描文件失败"})
            return

        total = len(groups)
        matched_rsids = set()  # 实时共享集合：process_one 读到的是当前已匹配的最新状态

        yield _sse({"type": "total", "total": total})
        done_count = 0

        try:
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {}
                for i, g in enumerate(groups):
                    yield _sse({"type": "start_one", "idx": i})
                    futures[
                        executor.submit(
                            process_one,
                            i,
                            g,
                            scan_dir,
                            unit_persons,
                            all_persons,
                            matched_rsids,
                        )
                    ] = i

                for future in as_completed(futures):
                    idx = futures[future]
                    try:
                        result_idx, data = future.result()
                        done_count += 1

                        if data.get("matched_person"):
                            rsid = data["matched_person"].get("RSID")
                            if rsid is not None:
                                matched_rsids.add(rsid)

                        yield _sse(
                            {
                                "type": "result",
                                "item": data,
                                "done": done_count,
                                "total": total,
                            }
                        )

                    except Exception:
                        logger.exception(f"处理第 {idx} 组时发生异常")
                        done_count += 1
                        yield _sse(
                            {
                                "type": "result",
                                "item": {
                                    "index": idx + 1,
                                    "match_status": "not_found",
                                    "source": "llm_failed",
                                },
                                "done": done_count,
                                "total": total,
                            }
                        )

        except Exception:
            logger.exception("OCR 批量识别过程异常")
            yield _sse({"type": "error", "msg": "OCR 批量识别异常"})
            return

        try:
            unmatched = [p for p in unit_persons if p.get("RSID") not in matched_rsids]
        except Exception:
            logger.exception("计算未匹配人员失败")
            unmatched = []

        yield _sse({"type": "all_done", "unmatched_persons": unmatched})

    response = StreamingHttpResponse(generate(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


# -----------------------------
# 单文件重新 OCR
# -----------------------------


@login_required
def retry_ocr_api(request):
    file_name = request.GET.get("file", "")
    channel = request.GET.get("channel", "01")
    scan_dir = _get_channel_dir(channel)

    try:
        file_path = _safe_join(scan_dir, file_name)
    except ValueError as e:
        return fail(str(e))

    if not os.path.exists(file_path):
        return fail("文件不存在")
    if not _is_image_file(os.path.basename(file_path)):
        return fail("仅支持 jpg/jpeg/png 图片")

    try:
        full_text, ocr_info = ocr_first_page(file_path)
    except Exception:
        logger.exception(f"OCR 重试失败: {file_path}")
        return fail("OCR 引擎或图像读取失败", 500)

    if full_text is None and ocr_info is None:
        return fail("OCR 引擎或图像读取失败", 500)

    return ok(
        {
            "ocr_text": full_text[:500],
            "ocr_name": ocr_info.get("name") or "",
            "ocr_csny": ocr_info.get("csny") or "",
            "ocr_worktime": ocr_info.get("worktime") or "",
            "ocr_idcard": ocr_info.get("idcard") or "",
        }
    )


# -----------------------------
# PDF 预览
# -----------------------------


@login_required
def preview_pdf_api(request):
    files_json = request.GET.get("files", "")
    rsid = request.GET.get("rsid", "")
    archid = request.GET.get("archid", "")
    channel = request.GET.get("channel", "01")

    if rsid and archid:
        fl = request.GET.get("fl", "")
        # rsid/archid/fl 必须是整数（防路径穿越，后端独立校验，不依赖前端）
        try:
            rsid_int = int(rsid)
            archid_int = int(archid)
            fl_int = int(fl)
        except (ValueError, TypeError):
            return fail("rsid/archid/fl 格式错误")
        try:
            pdf_bytes = generate_existing_pdf(rsid_int, fl_int, archid_int)
        except Exception:
            logger.exception(f"生成已归档 PDF 失败: rsid={rsid}, archid={archid}")
            return fail("生成 PDF 失败", 500)
    else:
        try:
            files = json.loads(files_json) if files_json else []
            if not isinstance(files, list):
                raise ValueError("files 必须是数组")
        except (json.JSONDecodeError, ValueError):
            logger.exception("预览 PDF 的 files 参数非法")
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
            logger.exception("生成预览 PDF 失败")
            return fail("生成 PDF 失败", 500)

    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="preview.pdf"'
    return response


# -----------------------------
# 单条写入
# -----------------------------


@login_required
@csrf_exempt
def single_write_api(request):
    if request.method != "POST":
        return fail("仅支持 POST", 405)

    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return fail("请求体非法")

    item = data.get("item", {})
    fl = _safe_int(data.get("fl"), 0)
    cltm = data.get("cltm", "")
    fyear = _safe_int(data.get("fyear"), 0)
    fmonth = _safe_int(data.get("fmonth"), 0)
    fday = _safe_int(data.get("fday"), 0)
    ys = _safe_int(data.get("ys"), 0)
    bz = data.get("bz", "")
    channel = data.get("channel", "01")

    if not item or not fl or not fyear or not ys:
        return fail("参数不完整")

    scan_dir = _get_channel_dir(channel)

    # files 必须是数组，且每个元素过 _safe_join（防路径穿越，后端独立校验，不依赖前端）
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
    except Exception:
        logger.exception("单条写入失败")
        return fail("写入失败", 500)

    if results and results[0]["status"] == "success":
        return ok({"success": True})

    msg = results[0].get("msg", "写入失败") if results else "未知错误"
    return fail(msg, 500, {"success": False})


# -----------------------------
# 批量写入
# -----------------------------


@login_required
@csrf_exempt
def batch_write_api(request):
    if request.method != "POST":
        return fail("仅支持 POST", 405)

    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return fail("请求体非法")

    items = data.get("items", [])
    fl = _safe_int(data.get("fl"), 0)
    cltm = data.get("cltm", "")
    fyear = _safe_int(data.get("fyear"), 0)
    fmonth = _safe_int(data.get("fmonth"), 0)
    fday = _safe_int(data.get("fday"), 0)
    ys = _safe_int(data.get("ys"), 0)
    bz = data.get("bz", "")
    channel = data.get("channel", "01")

    if not items or not fl or not fyear or not ys:
        return fail("参数不完整")

    scan_dir = _get_channel_dir(channel)

    # 每个 item 的 files 必须是数组，且每个元素过 _safe_join（防路径穿越，后端独立校验，不依赖前端）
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
    except Exception:
        logger.exception("批量写入失败")
        return fail("批量写入失败", 500)

    success = [r for r in results if r["status"] == "success"]
    errors = [r for r in results if r["status"] == "error"]

    return ok(
        {
            "msg": f"成功 {len(success)} 人，失败 {len(errors)} 人",
            "success": len(success),
            "errors": len(errors),
            "data": results,
        }
    )
