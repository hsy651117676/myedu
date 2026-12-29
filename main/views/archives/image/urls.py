"""
this:myedu/main/views/archives/image/urls.py
urls:archives/image/
"""

from django.urls import path
from main.views.archives.image import scan_viewer
from . import image_editor
from . import scan_upload
from . import scan_edit
from . import scan_stats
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
    # 扫描作业专用材料树（tree iframe 内嵌页，口径对齐 C# 客户端）
    path("scan-tree-embed/", image_editor.scan_tree_page, name="scan_tree_embed"),
    # ===== 网页修图（操作栈 + 内存重放） =====
    path("api/version/", scan_edit.api_version, name="scan_edit_version"),
    path("api/pages/", scan_edit.api_pages, name="scan_edit_pages"),
    path("api/preview/", scan_edit.api_preview, name="scan_edit_preview"),
    path("api/analyze/", scan_edit.api_analyze, name="scan_edit_analyze"),
    path("api/heartbeat/", scan_edit.api_heartbeat, name="scan_edit_heartbeat"),
    path("api/release/", scan_edit.api_release, name="scan_edit_release"),
    path("api/save-page/", scan_edit.api_save_page, name="scan_edit_save_page"),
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
]
