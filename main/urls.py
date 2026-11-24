"""
this:myedu/main/urls.py
业务主路由
"""

from django.urls import path, re_path, include
from django.conf.urls.static import static
from django.conf import settings
from main.system_admin.views import placeholder
from .views import home as home_views

urlpatterns = [
    # ==================== 主页 ====================
    path("", home_views.home_view, name="home"),
    path(
        "welcome/",
        home_views.welcome,
    ),
    path(
        "api/ai-chat/",
        home_views.ai_chat_api,
    ),
    # ==================== 人口管理 ====================
    path(
        "population/",
        include(("main.views.population.urls", "population"), namespace="population"),
    ),
    # ==================== 常用工具 ====================
    path(
        "tools/",
        include(("main.views.tools.urls", "tools"), namespace="tools"),
    ),
    # ==================== 档案系统管理 ====================
    path(
        "archivesSystem/",
        include(
            ("main.views.archivesSystem.urls", "archivesSystem"),
            namespace="archivesSystem",
        ),
    ),
    # ==================== 系统管理 ====================
    path("", include("main.system_admin.urls")),
    # ==================== 档案模块 ====================
    path(
        "archives/",
        include(("main.views.archives.urls", "archives"), namespace="archives"),
    ),
    # ==================== 业务模块 ====================
    path(
        "business/",
        include(("main.views.business.urls", "business"), namespace="business"),
    ),
    # ==================== 组件 ====================
    path(
        "components/",
        include(("main.views.components.urls", "components"), namespace="components"),
    ),
]

if settings.DEBUG:
    urlpatterns += static(
        settings.STATIC_URL, document_root=settings.STATICFILES_DIRS[0]
    )
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
