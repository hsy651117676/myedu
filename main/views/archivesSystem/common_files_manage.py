"""
this:myedu/main/views/archivesSystem/common_files_manage.py
html:myedu/templates/archivesSystem/common_files_manage.html
功能：常用文件 - 管理页的视图与 API：列表 / 人员查询、上传、改名改类别改
      年度、删除、更新 PDF、新增类别。

职责边界：
  - rename_api  -> update_file_info : 只改 CommonFiles（归档信息 + 磁盘搬迁）
  - save_api(update_persons) -> update_persons_only : 只改 CommonFilePersons（人员）
  - 两者互不越界；Year 是 int，入口统一校验/归一化。
"""

import json
import hashlib
import os
import logging

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt

from . import common_files_service as service

logger = logging.getLogger(__name__)


def _file_id(value):
    """把前端传来的文件 ID 转成整数；非法值返回 None。"""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _resolve_file_id(raw_id, file_no):
    """优先用文件 ID；没有 ID 时按文号反查（兼容旧页面）。

    文号重号时返回错误，绝不猜一个去操作，避免删 / 改到另一份文件。
    返回 (file_id, err_msg)。
    """
    file_id = _file_id(raw_id)
    if file_id is not None:
        return file_id, None
    file_no = (file_no or "").strip()
    if not file_no:
        return None, "缺少文件 ID"
    ids = service.file_ids_by_no(file_no)
    if len(ids) == 1:
        return ids[0], None
    if not ids:
        return None, "文件不存在或已被删除"
    return None, f"文号 {file_no} 对应多份文件，请刷新页面后重试"


def _normalize_year(raw_year):
    """把 Year 归一化成 int（Year 列是 int NOT NULL）。

    返回 (year_int, err_msg)；raw_year 为空或非法时 err_msg 非空。
    """
    if raw_year is None or (isinstance(raw_year, str) and not raw_year.strip()):
        return None, "年度不能为空"
    try:
        return int(str(raw_year).strip()), None
    except (TypeError, ValueError):
        return None, "年度必须是数字，如 2025"


@login_required
def manage_page(request):
    return render(request, "archivesSystem/common_files_manage.html")


@login_required
def manage_list_api(request):
    try:
        rows, total = service.query_files_grouped(
            category=request.GET.get("category", "").strip(),
            year=request.GET.get("year", "").strip(),
            page=service._int_param(request.GET.get("page"), 1),
            page_size=service._int_param(request.GET.get("pageSize"), 20, 1),
        )
        return JsonResponse({"code": 0, "data": rows, "total": total})
    except Exception as e:
        logger.exception("查询管理列表失败")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
def persons_api(request):
    file_id = _file_id(request.GET.get("fileId", ""))
    file_no = request.GET.get("fileNo", "")
    if file_id is None and not file_no:
        return JsonResponse({"code": 400})
    try:
        if file_id is not None:
            data = service.query_persons_by_file_id(file_id)
        else:
            data = service.query_persons_by_fileno(file_no)
        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        logger.exception("查询人员失败")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@csrf_exempt
def save_api(request):
    """保存入口：
      - action=update_persons：只更新人员（CommonFilePersons），不碰归档字段
      - action=delete        ：删除文件（含人员，真删除）
    归档字段（Category/Year/FileName/FileNo）请走 rename_api。
    """
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})

    action = data.get("action")
    if action not in ("update_persons", "delete"):
        return JsonResponse({"code": 400, "msg": "未知操作"})
    try:
        # 一律按文件 ID 定位：文号可能重号
        file_id, id_err = _resolve_file_id(
            data.get("FileId", ""), data.get("FileNo", "")
        )
        if file_id is None:
            return JsonResponse({"code": 400, "msg": id_err})

        if action == "update_persons":
            # 只取 persons；Category/Year/FileName/FileNo 一律忽略
            try:
                ok, msg = service.update_persons_only(file_id, data.get("persons", []))
            except ValueError as ve:
                return JsonResponse({"code": 1, "msg": str(ve)})
            if not ok:
                return JsonResponse({"code": 1, "msg": msg})
        elif action == "delete":
            if not service.delete_file(file_id):
                return JsonResponse({"code": 1, "msg": "文件不存在或已被删除"})
        else:
            return JsonResponse({"code": 400, "msg": "未知操作"})
        return JsonResponse({"code": 0, "msg": "操作成功"})
    except Exception as e:
        logger.exception("保存失败")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@csrf_exempt
def rename_api(request):
    """修改归档信息（文号/类别/年度/文件名），含磁盘搬迁；不碰人员。"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})

    try:
        file_id, id_err = _resolve_file_id(
            data.get("FileId", ""), data.get("oldFileNo", "")
        )
        if file_id is None:
            return JsonResponse({"code": 400, "msg": id_err})

        year_int, year_err = _normalize_year(data.get("Year", ""))
        if year_err:
            return JsonResponse({"code": 400, "msg": year_err})

        ok, msg = service.update_file_info(
            file_id,
            data.get("FileNo", ""),
            data.get("Category", ""),
            year_int,
            data.get("FileName", ""),
        )
        return JsonResponse({"code": 0 if ok else 1, "msg": msg})
    except Exception as e:
        logger.exception("修改文件信息失败")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@csrf_exempt
def upload_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})

    category = request.POST.get("category", "").strip()
    year = request.POST.get("year", "").strip()
    file_no = request.POST.get("fileNo", "").strip()
    uploaded_file = request.FILES.get("file")
    persons_str = request.POST.get("persons", "")

    if not category or not year or not uploaded_file:
        return JsonResponse({"code": 400, "msg": "类别、年度和文件不能为空"})
    # Year 列是 int，非数字会抛 Msg 245
    try:
        year_int = int(str(year).strip())
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "年度必须是数字，如 2025"})
    if file_no == service.PLACEHOLDER_FILE_NO:
        return JsonResponse({"code": 400, "msg": "该文号为系统保留值"})

    try:
        category_safe = service.safe_filename(category)
        year_safe = service.safe_filename(str(year_int))
        file_name = service.safe_filename(uploaded_file.name)
    except ValueError as e:
        return JsonResponse({"code": 400, "msg": str(e)})

    md5 = hashlib.md5()
    for chunk in uploaded_file.chunks():
        md5.update(chunk)
    md5_hash = md5.hexdigest()

    try:
        persons = json.loads(persons_str) if persons_str else []
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "人员数据格式错误"})
    if not isinstance(persons, list):
        return JsonResponse({"code": 400, "msg": "人员数据格式错误"})
    # 空姓名不落库（历史空壳行就是"置空不删行"攒出来的）
    persons = [
        p
        for p in persons
        if isinstance(p, dict) and (p.get("personName") or "").strip()
    ]

    relative_path = os.path.join(category_safe, year_safe, file_name)
    full_path = service.build_full_path(relative_path)

    if not os.path.abspath(full_path).startswith(
        os.path.abspath(service.BASE_DIR) + os.sep
    ):
        return JsonResponse({"code": 400, "msg": "非法文件路径"})

    # ① 内容查重：判据 MD5，范围整库
    same_md5 = service.find_by_md5(md5_hash)
    if same_md5:
        hit = same_md5[0]
        return JsonResponse(
            {
                "code": 2,
                "msg": (
                    f"该文件已归档在「{hit.get('Category') or '未分类'}/"
                    f"{hit.get('Year') or '无年度'}」，文件名 {hit.get('FileName') or ''}"
                    f"（ID {hit['ID']}）。确认后可把它移动到当前选定的类别/年度，不会重复保存"
                ),
                "data": hit,
            }
        )

    # ② 同一位置已有同名档案、内容不同：应走『更新PDF』
    exists_rows = service.find_by_path(relative_path)
    if exists_rows:
        return JsonResponse(
            {
                "code": 1,
                "msg": (
                    f"同一位置已有同名档案（ID {exists_rows[0]['ID']}），但内容不同。"
                    "如需替换内容，请用『更新PDF』"
                ),
            }
        )

    had_file = os.path.exists(full_path)
    if had_file:
        logger.warning(f"覆盖无档案记录的残留文件: {full_path}")

    os.makedirs(os.path.dirname(full_path), exist_ok=True)

    try:
        with open(full_path, "wb") as f:
            for chunk in uploaded_file.chunks():
                f.write(chunk)

        file_size = os.path.getsize(full_path)
        file_type = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""

        service.insert_file(
            category_safe,
            year_int,
            file_no,
            file_name,
            relative_path,
            file_size,
            file_type,
            md5_hash,
            request.user.username,
            persons,
        )
    except Exception as e:
        # 入库失败要把本次新写下的文件删掉；覆盖的是历史残留则保留
        if not had_file:
            try:
                if os.path.isfile(full_path):
                    os.remove(full_path)
            except OSError:
                logger.warning(f"清理上传残留文件失败: {full_path}")
        if service.is_unique_violation(e):
            return JsonResponse(
                {"code": 1, "msg": "该文件或该位置已存在档案，未重复保存"}
            )
        if isinstance(e, ValueError):
            return JsonResponse({"code": 1, "msg": str(e)})
        logger.exception("上传文件失败")
        return JsonResponse({"code": 500, "msg": str(e)})

    return JsonResponse({"code": 0, "msg": "上传成功"})


@login_required
@csrf_exempt
def update_pdf_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 1, "msg": "方法不允许"})

    file_id, id_err = _resolve_file_id(
        request.POST.get("file_id", ""), request.POST.get("file_no", "")
    )
    uploaded_file = request.FILES.get("file")

    if file_id is None:
        return JsonResponse({"code": 1, "msg": id_err})
    if not uploaded_file:
        return JsonResponse({"code": 1, "msg": "参数不完整"})

    success, msg = service.update_pdf_file(file_id, uploaded_file)
    return JsonResponse({"code": 0 if success else 1, "msg": msg})


@login_required
@csrf_exempt
def add_category_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "方法不允许"})
    try:
        data = json.loads(request.body)
        category_name = data.get("category", "").strip()
        if not category_name:
            return JsonResponse({"code": 400, "msg": "类别名称不能为空"})
        success, msg = service.add_category(category_name)
        return JsonResponse({"code": 0 if success else 1, "msg": msg})
    except Exception as e:
        logger.exception("新增类别失败")  # ← 补这行
        return JsonResponse({"code": 500, "msg": str(e)})
