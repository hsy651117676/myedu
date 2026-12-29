"""
this:myedu/main/views/business/urls.py
urls:business/
"""

from django.urls import path
from main.views.business import archive_read
from . import archive_borrow
from . import archive_transfer
from . import archive_receive
from . import query_stats
from . import transfer_print
from . import student_archives
from . import archive_stats
from . import meeting_stats
from . import digitize_stats

app_name = "business"

urlpatterns = [
    # 档案查阅
    path("look/", archive_read.page, name="archive-look"),
    path("api/look/list/", archive_read.list_api, name="look-list"),
    path("api/look/save/", archive_read.save_api, name="look-save"),
    path("api/look/persons/", archive_read.persons_api, name="look-persons"),
    path("api/look/suggest/", archive_read.suggest_api, name="look-suggest"),
    # 档案借阅
    path("borrow/", archive_borrow.page, name="archive-borrow"),
    path("api/borrow/list/", archive_borrow.list_api, name="borrow-list"),
    path("api/borrow/save/", archive_borrow.save_api, name="borrow-save"),
    path("api/borrow/persons/", archive_borrow.persons_api, name="borrow-persons"),
    path("api/borrow/suggest/", archive_borrow.suggest_api, name="borrow-suggest"),
    # 档案传递
    path("transfer/", archive_transfer.page, name="archive-transfer"),
    path("api/transfer/list/", archive_transfer.list_api, name="transfer-list"),
    path("api/transfer/save/", archive_transfer.save_api, name="transfer-save"),
    path(
        "api/transfer/persons/", archive_transfer.persons_api, name="transfer-persons"
    ),
    # 档案接收
    path("receive/", archive_receive.page, name="archive-receive"),
    path("api/receive/list/", archive_receive.list_api, name="receive-list"),
    path("api/receive/save/", archive_receive.save_api, name="receive-save"),
    path("api/receive/persons/", archive_receive.persons_api, name="receive-persons"),
    # 查借阅统计（四类业务各自独立成页）
    path("query/", query_stats.page, {"biz": "borrow"}, name="query-stats"),
    path("query/<str:biz>/", query_stats.page, name="query-stats-biz"),
    path("api/query/<str:biz>/stats/", query_stats.stats_api, name="query-stats-api"),
    path(
        "api/query/<str:biz>/detail/", query_stats.detail_api, name="query-detail-api"
    ),
    path(
        "api/query/<str:biz>/export-summary/",
        query_stats.export_summary_api,
        name="query-export-summary",
    ),
    path(
        "api/query/<str:biz>/export-detail/",
        query_stats.export_detail_api,
        name="query-export-detail",
    ),
    # 转递打印
    path("transfer/print/", transfer_print.print_page, name="transfer-print"),
    path(
        "transfer/print/excel/",
        transfer_print.export_excel,
    ),
    path("transfer/print/pdf/", transfer_print.export_pdf, name="transfer-print-pdf"),
    # 学生档案
    path("student-archives/", student_archives.page),
    path("api/student-archives/list/", student_archives.list_api),
    path("api/student-archives/save/", student_archives.save_api),
    path("api/student-archives/delete/", student_archives.delete_api),
    path("student-archives/print/", student_archives.print_view),
    path("student-archives/print/excel/", student_archives.print_excel_api),
    path("student-archives/print/pdf/", student_archives.print_pdf_api),
    # 档案库存统计
    path("archive-stats/", archive_stats.page),
    path("api/archive-stats/", archive_stats.stats_api),
    path("api/archive-stats/detail/", archive_stats.detail_api),
    path("api/archive-stats/export/", archive_stats.export_api),
    path("api/archive-stats/checked/", archive_stats.checked_api),
    path("api/archive-stats/export-detail/", archive_stats.export_detail_api),
    path("api/archive-stats/detail-by-range/", archive_stats.detail_by_range_api),
    # 党组会上会统计
    path("meeting-stats/", meeting_stats.page),
    path("api/meeting-stats/", meeting_stats.stats_api),
    path("api/meeting-stats/checked/", meeting_stats.checked_api),
    path("api/meeting-stats/detail-by-range/", meeting_stats.detail_by_range_api),
    path("api/meeting-stats/export/", meeting_stats.export_api),
    path("api/meeting-stats/export-detail/", meeting_stats.export_detail_api),
    # 档案数字化统计（分单位）
    path("digitize-stats/", digitize_stats.page),
    path("api/digitize-tree/", digitize_stats.tree_api),
    path("api/digitize-stats/", digitize_stats.stats_api),
]
