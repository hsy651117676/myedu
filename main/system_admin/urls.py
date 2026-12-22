"""
this:myedu/main/system_admin/urls.py
urls: path("", include("main.system_admin.urls")),

改动说明：
  1. 档案用户管理（archive-users / api/archive-users/* / api/depart-list/）
     与平台用户管理（platform-users / api/platform-users/*）整体下线，
     合并为 user_manage 的四个入口。
  2. 「组和菜单管理」原样保留，已从 platform_users 拆到 group_admin，
     platform_users.py 与 archive_users.py 可以整份删除。
  3. 因为 main/urls.py 是以 path("", include(...)) 挂载的，这里的路径就是根路径。
  4. /user-yhbh/ 一并下线，views.py 整份不再被引用，可以删除。
"""

from django.urls import path
from . import menus
from . import auth
from . import user_manage
from . import group_admin


urlpatterns = [
    path("menus/", menus.menu_api, name="menu-api"),
    path("api/login/", auth.login_api, name="login-api"),
    # ==================== 用户管理（档案身份 + 平台账号，一人一行） ====================
    path("system-users/", user_manage.page, name="system-users"),
    path("api/system-users/list/", user_manage.list_api, name="system-users-list"),
    path("api/system-users/save/", user_manage.save_api, name="system-users-save"),
    path(
        "api/system-users/options/",
        user_manage.options_api,
        name="system-users-options",
    ),
    # ==================== 认证 ====================
    path("login/", auth.login_view, name="login"),
    path("register/", auth.register_view, name="register"),
    path("forgot-pwd/", auth.forgot_pwd_view, name="forgot_pwd"),
    path("send-reset-code/", auth.send_reset_code, name="send_reset_code"),
    path("logout/", auth.logout_view, name="logout"),
    path("change-pwd/", auth.change_pwd, name="change_pwd"),
    path("base-info/", auth.base_info_view, name="base_info"),
    path("captcha/", auth.generate_captcha, name="captcha"),
    path("send-email-code/", auth.send_email_code, name="send_email_code"),
    # ==================== 组和菜单管理（与账号管理是两件事，保留） ====================
    path("groups/", group_admin.groups_page, name="platform-groups"),
    path(
        "api/platform-groups/list/",
        group_admin.group_list_api,
        name="platform-groups-list",
    ),
    path(
        "api/platform-groups/save/",
        group_admin.group_save_api,
        name="platform-groups-save",
    ),
    path("api/menu-tree/", group_admin.menu_tree_api, name="menu-tree"),
    path("api/group-menus/", group_admin.group_menus_api, name="group-menus"),
    path(
        "api/group-menus/save/",
        group_admin.group_menus_save_api,
        name="group-menus-save",
    ),
]
