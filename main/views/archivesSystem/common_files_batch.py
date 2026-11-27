"""
this:myedu/main/views/archivesSystem/common_files_batch.py
html:myedu/templates/archivesSystem/common_files_batch_dialog.html
功能：常用文件 - 批量新增弹窗与批量入库 API（最多 200 个，支持 pdf/docx/xlsx）。
"""

import hashlib
import json
import logging
import os

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt

from . import common_files_service as service

logger = logging.getLogger(__name__)

BATCH_EXT = {"pdf", "docx", "xlsx"}
MAX_FILES = 200


@login_required
def batch_dialog(request):
    return render(request, "archivesSystem/common_files_batch_dialog.html")


def _stem(name):
    """文件名去后缀，用作默认文号。"""
    base = os.path.basename(name or "")
    return base.rsplit(".", 1)[0] if "." in base else base


@login_required
@csrf_exempt
def batch_upload_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "方法不允许"})

    category = (request.POST.get("category") or "").strip()
    year = (request.POST.get("year") or "").strip()
    if not category or not year:
        return JsonResponse({"code": 400, "msg": "类别和年度必须选择"})
    try:
        int(str(year).strip())
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "年度必须是数字，如 2025"})

    files = request.FILES.getlist("files")
    if not files:
        return JsonResponse({"code": 400, "msg": "没有收到文件"})
    if len(files) > MAX_FILES:
        return JsonResponse({"code": 400, "msg": f"一次最多 {MAX_FILES} 个文件"})

    try:
        meta = json.loads(request.POST.get("meta") or "[]")
        if not isinstance(meta, list):
            raise ValueError
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "文件信息格式错误"})

    try:
        category_safe = service.safe_filename(category)
        year_safe = service.safe_filename(year)
    except ValueError as e:
        return JsonResponse({"code": 400, "msg": str(e)})

    results = []
    added = 0
    for idx, uf in enumerate(files):
        item = meta[idx] if idx < len(meta) and isinstance(meta[idx], dict) else {}
        raw_name = os.path.basename(uf.name or "")
        ext = raw_name.rsplit(".", 1)[-1].lower() if "." in raw_name else ""

        if ext not in BATCH_EXT:
            results.append(
                {
                    "fileName": raw_name,
                    "status": "skip",
                    "msg": "只支持 pdf / docx / xlsx",
                }
            )
            continue

        try:
            file_name = service.safe_filename(raw_name)
        except ValueError as e:
            results.append({"fileName": raw_name, "status": "skip", "msg": str(e)})
            continue

        # 文号默认取文件名去后缀；人员默认 1 条、姓名=文号
        file_no = (item.get("fileNo") or "").strip() or _stem(file_name)
        person_name = (item.get("personName") or "").strip() or file_no

        if file_no == service.PLACEHOLDER_FILE_NO:
            results.append(
                {"fileName": raw_name, "status": "skip", "msg": "该文号为系统保留值"}
            )
            continue

        relative_path = os.path.join(category_safe, year_safe, file_name)
        full_path = service.build_full_path(relative_path)
        if not os.path.abspath(full_path).startswith(
            os.path.abspath(service.BASE_DIR) + os.sep
        ):
            results.append(
                {"fileName": raw_name, "status": "skip", "msg": "非法文件路径"}
            )
            continue

        content = uf.read()
        md5_hash = hashlib.md5(content).hexdigest()

        # ① 整库按 MD5 查重
        hit = service.find_by_md5(md5_hash)
        if hit:
            h = hit[0]
            where = f"{h.get('Category') or '未分类'}/{h.get('Year') or '无年度'}"
            results.append(
                {
                    "fileName": raw_name,
                    "status": "skip",
                    "msg": f"库里已有同一文件（{where}，{h.get('FileName') or ''}）",
                }
            )
            continue

        # ② 同位置已有同名档案但内容不同：应走『更新PDF』
        if service.find_by_path(relative_path):
            results.append(
                {
                    "fileName": raw_name,
                    "status": "skip",
                    "msg": "同一位置已有同名档案、内容不同，请用『更新PDF』替换",
                }
            )
            continue

        had_file = os.path.exists(full_path)
        try:
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            with open(full_path, "wb") as f:
                f.write(content)
            service.insert_file(
                category_safe,
                year_safe,
                file_no,
                file_name,
                relative_path,
                len(content),
                ext,
                md5_hash,
                request.user.username,
                [{"personName": person_name, "summary": ""}],
            )
            added += 1
            results.append({"fileName": raw_name, "status": "ok", "msg": ""})
        except Exception as e:
            if not had_file:
                try:
                    if os.path.isfile(full_path):
                        os.remove(full_path)
                except OSError:
                    logger.warning(f"清理批量新增残留文件失败: {full_path}")
            if service.is_unique_violation(e):
                msg = "该文件或该位置已存在档案，未重复保存"
            elif isinstance(e, ValueError):
                msg = str(e)
            else:
                logger.exception("批量新增失败")
                msg = str(e)
            results.append({"fileName": raw_name, "status": "fail", "msg": msg})

    return JsonResponse(
        {
            "code": 0,
            "data": {
                "total": len(files),
                "added": added,
                "skipped": [r for r in results if r["status"] == "skip"],
                "failed": [r for r in results if r["status"] == "fail"],
            },
        }
    )
