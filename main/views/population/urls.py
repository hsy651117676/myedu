# -*- coding: utf-8 -*-
"""
this:myedu/main/views/population/urls.py
urls:population/
行政区划与人口管理模块 - 路由汇总
"""

from django.urls import path
from . import (
    region_stats,
    region_manage,
    person_key_edit,
    person_base_edit,
    person_query,
)

app_name = "population"

urlpatterns = [
    # ==========================================
    # 模块一：行政区划管理
    # ==========================================
    path("region-manage/", region_manage.page, name="region-manage"),
    path("api/region-manage/tree/", region_manage.tree_api, name="region-tree-api"),
    path(
        "api/region-manage/cascader/",
        region_manage.cascader_api,
        name="region-cascader-api",
    ),
    path("api/region-manage/save/", region_manage.save_api, name="region-save-api"),
    # 补登记：前端“停用节点”按钮调用的是 delete/，之前缺这条路由，点了必然 404
    path(
        "api/region-manage/delete/",
        region_manage.delete_api,
        name="region-delete-api",
    ),
    # name_all 全量回填（运维用）
    path(
        "api/region-manage/rebuild-name-all/",
        region_manage.rebuild_name_all_api,
        name="region-rebuild-name-all-api",
    ),
    # ==========================================
    # 模块二：关键数据变更 (超管/人口管理员)
    # ==========================================
    path("person-key-edit/", person_key_edit.page, name="person-key-edit"),
    path("api/person-key/query/", person_key_edit.query_api, name="person-key-query"),
    path(
        "api/person-key/update/", person_key_edit.update_api, name="person-key-update"
    ),
    path(
        "api/person-key/preview-impact/",
        person_key_edit.preview_impact_api,
        name="person-key-preview",
    ),
    # ==========================================
    # 模块三：基本信息变更与采集 (普通业务)
    # ==========================================
    path("person-base-edit/", person_base_edit.page, name="person-base-edit"),
    path("api/person-base/list/", person_base_edit.list_api, name="person-base-list"),
    path("api/person-base/save/", person_base_edit.save_api, name="person-base-save"),
    # ==========================================
    # 模块四：人员信息查询与家庭溯源
    # ==========================================
    path("person-query/", person_query.page, name="person-query"),
    path("api/person-query/list/", person_query.list_api, name="person-query-list"),
    path(
        "api/person-query/family/",
        person_query.family_query_api,
        name="person-query-family",
    ),
    # ==========================================
    # 附加：人口结构统计大屏
    # ==========================================
    path("region-stats/", region_stats.page, name="region-stats"),
    path("api/stats/overview/", region_stats.overview_api, name="stats-overview-api"),
    path("api/stats/town/", region_stats.town_api, name="stats-town-api"),
    path("api/stats/drill/", region_stats.drill_api, name="stats-drill-api"),
    path(
        "api/stats/analysis/", region_stats.analysis_data_api, name="stats-analysis-api"
    ),
]
