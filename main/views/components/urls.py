# -*- coding: utf-8 -*-
"""
this:myedu/main/views/components/urls.py
urls:/components/
公共组件（人员搜索、组织/档案/单位树、区划树与级联）
"""

import os
from django.conf import settings
from django.http import HttpResponse
from django.urls import path
from main.views.components import (
    person_search,
    org_tree,
    archive_tree,
    scan_stats,
    region_tree,
)

app_name = "components"


def _serve_template(rel_path):
    """模板内嵌页面统一读取"""

    def _view(request):
        path = os.path.join(settings.BASE_DIR, "templates", rel_path)
        with open(path, "r", encoding="utf-8") as f:
            return HttpResponse(f.read())

    return _view


urlpatterns = [
    # 页面
    path(
        "person-panel-embed/",
        _serve_template("components/person_panel_embed.html"),
        name="person_panel_embed",
    ),
    path(
        "archive-tree-embed/",
        _serve_template("components/archive_tree_embed.html"),
        name="archive_tree_embed",
    ),
    path(
        "unit-tree-embed/",
        _serve_template("components/unit_tree_embed.html"),
        name="unit_tree_embed",
    ),
    # API
    path("person-search/", person_search.person_search_api, name="person_search"),
    path("tree/", org_tree.tree_root_api, name="tree_root"),
    path("tree-children/", org_tree.tree_children_api, name="tree_children"),
    path("archive-tree/", archive_tree.archive_tree_api, name="archive_tree"),
    path("scan-stats/", scan_stats.scan_stats_api, name="scan_stats"),
    path(
        "archive-tree-all/", archive_tree.archive_tree_all_api, name="archive-tree-all"
    ),
    # 区划组件页面
    path("region-tree/", region_tree.region_tree_page, name="region_tree_page"),
    path(
        "region-cascade/", region_tree.region_cascade_page, name="region_cascade_page"
    ),
    path(
        "region-tree-manage/",
        region_tree.region_tree_manage_page,
        name="region_tree_manage",
    ),
    # 区划接口
    path("region-tree-api/", region_tree.region_tree_api, name="region_tree_api"),
    path(
        "region-children-api/",
        region_tree.region_children_api,
        name="region_children_api",
    ),
    path(
        "region-search-api/",
        region_tree.region_search_api,
        name="region_search_api",
    ),
    path("region-path-api/", region_tree.region_path_api, name="region-path-api"),
]
