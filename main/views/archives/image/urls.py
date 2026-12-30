"""
this:myedu/main/views/archives/image/urls.py
urls:archives/image/
note: 网页修图那几条（scan_edit）用 getattr 容错挂载——生产上 scan_edit.py 的版本
      可能比工作副本旧、缺其中某个视图（例如 api_page_image）。缺了只跳过该条路由，
      不能让一条路由把整个 urls 导入搞崩，否则 manage.py 的任何命令都起不来。
"""

from django.urls import path
from main.views.archives.image import scan_viewer
from . import image_editor
from . import hd_editor
from . import scan_upload
from . import scan_edit
from . import scan_stats
from . import scan_orphan
from .ocr import ocr_views
from .ocr import ocr_process_api

app_name = "archive_image"

urlpatterns = [
    path("scan/", scan_viewer.scan_page, name="scan_page"),
    path("api/scan-check/", scan_viewer.api_check_scan, name="scan_check"),
    path(
        "api/scan-generate-pdf/", scan_viewer.api_generate_pdf, name="scan_generate_pdf"
    ),
    path(
        "api/batch-generate-pdf/",
        scan_viewer.api_batch_generate_pdf,
        name="batch_generate_pdf",
    ),
    path("api/scan-pdf/", scan_viewer.serve_pdf, name="scan_pdf"),
    path("editor/", image_editor.page, name="image-editor"),
    # ===== 高清图像处理（YS → GQ，DA/T 31-2017 600dpi） =====
    path("hd/", hd_editor.page, name="hd-editor"),
    path("hd/api/materials/", hd_editor.api_materials, name="hd-materials"),
    path("hd/api/pages/", hd_editor.api_pages, name="hd-pages"),
    path("hd/api/img/", hd_editor.api_img, name="hd-img"),
    path("hd/api/convert-one/", hd_editor.api_convert_one, name="hd-convert-one"),
    path(
        "hd/api/convert-material/",
        hd_editor.api_convert_material,
        name="hd-convert-material",
    ),
    # ===== 整卷批量转高清：后台跑 + 弹窗进度 =====
    path(
        "hd/api/convert-volume/", hd_editor.api_convert_volume, name="hd-convert-volume"
    ),
    path(
        "hd/api/batch-progress/", hd_editor.api_batch_progress, name="hd-batch-progress"
    ),
    path("hd/api/batch-cancel/", hd_editor.api_batch_cancel, name="hd-batch-cancel"),
    path("hd/api/paint/", hd_editor.api_paint, name="hd-paint"),
    # 扫描作业专用材料树（tree iframe 内嵌页，口径对齐 C# 客户端）
    path("scan-tree-embed/", image_editor.scan_tree_page, name="scan_tree_embed"),
    # ===== 原有 =====
    path("api/upload-scan/", scan_upload.upload_scan_api, name="scan-upload-scan"),
    path("clean-orphans/", scan_upload.clean_orphans_api, name="clean-orphans"),
    path("api/delete-scan/", scan_upload.delete_scan_api, name="scan-delete-scan"),
    path("api/download-zip/", scan_viewer.api_download_zip, name="download_zip"),
    path(
        "api/update-page-count/",
        scan_upload.update_page_count_api,
        name="update_page_count",
    ),
    path("api/person-info/", scan_viewer.api_person_info, name="person_info"),
    path("ocr-batch/", ocr_views.page, name="ocr_batch_page"),
    path("ocr/api/units/", ocr_views.unit_list_api),
    path("ocr/api/categories/", ocr_views.category_tree_api),
    path("ocr/api/persons/", ocr_views.unit_persons_api),
    path("ocr/api/structure/", ocr_views.detect_structure_api),
    path("ocr/api/existing-count/", ocr_views.existing_count_api),
    path("ocr/api/pipeline/", ocr_process_api.ocr_verify_api),
    path("ocr/api/retry/", ocr_views.retry_ocr_api),
    path("ocr/api/preview-pdf/", ocr_views.preview_pdf_api),
    path("ocr/api/write-single/", ocr_views.single_write_api),
    path("ocr/api/write-batch/", ocr_views.batch_write_api),
    path("scan-stats/", scan_stats.page, name="scan_stats_page"),
    path("api/scan-stats-unit-list/", scan_stats.unit_list_api),
    path("api/scan-stats-data/", scan_stats.stats_api),
    # ===== 孤立扫描件：单位整体清查（隔离，不销毁） =====
    path("orphan-audit/", scan_orphan.page, name="orphan_audit_page"),
    path("api/orphan-audit/units/", scan_orphan.units_api, name="orphan_audit_units"),
    path("api/orphan-audit/run/", scan_orphan.run_api, name="orphan_audit_run"),
    path(
        "api/orphan-audit/progress/",
        scan_orphan.progress_api,
        name="orphan_audit_progress",
    ),
    path(
        "api/orphan-audit/result/", scan_orphan.result_api, name="orphan_audit_result"
    ),
]

for _pattern, _name, _view_name in (
    ("api/version/", "scan_edit_version", "api_version"),
    ("api/pages/", "scan_edit_pages", "api_pages"),
    ("api/page-image/", "scan_edit_page_image", "api_page_image"),
    ("api/preview/", "scan_edit_preview", "api_preview"),
    ("api/analyze/", "scan_edit_analyze", "api_analyze"),
    ("api/heartbeat/", "scan_edit_heartbeat", "api_heartbeat"),
    ("api/release/", "scan_edit_release", "api_release"),
    ("api/save-page/", "scan_edit_save_page", "api_save_page"),
):
    _view = getattr(scan_edit, _view_name, None)
    if _view is not None:
        urlpatterns.append(path(_pattern, _view, name=_name))
