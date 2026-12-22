"""
系统管理：组和菜单
this: main/system_admin/group_admin.py
html: templates/system/users/platform_groups.html
mysql: main_usergroup, main_menu, main_menugroup
route: /groups/、/api/platform-groups/list|save/、/api/menu-tree/、/api/group-menus/、/api/group-menus/save/
permission: @login_required + @admin_required（组和菜单是提权入口，必须管理员）
"""

import json
import logging

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt

from main.models import Menu, MenuGroup, UserGroup
from main.utils.decorators import admin_required

logger = logging.getLogger(__name__)


@login_required
@admin_required
def groups_page(request):
    return render(request, "system/users/platform_groups.html")


# ==================== 用户组 ====================


@login_required
@admin_required
def group_list_api(request):
    groups = list(UserGroup.objects.all().values("id", "name", "code", "description"))
    return JsonResponse({"code": 0, "data": groups})


@csrf_exempt
@login_required
@admin_required
def group_save_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})

    if data.get("action") == "delete":
        UserGroup.objects.filter(id=data.get("id")).delete()
        return JsonResponse({"code": 0, "msg": "已删除"})

    groups = data.get("groups", [])
    for g in groups:
        if g.get("id"):
            UserGroup.objects.filter(id=g["id"]).update(
                name=g.get("name", ""),
                code=g.get("code", ""),
                description=g.get("description", ""),
            )
        else:
            UserGroup.objects.create(
                name=g.get("name", ""),
                code=g.get("code", ""),
                description=g.get("description", ""),
            )
    return JsonResponse({"code": 0, "msg": "保存成功"})


# ==================== 菜单权限 ====================


@login_required
@admin_required
def menu_tree_api(request):
    menus = Menu.objects.filter(is_active=True).order_by("sort")
    tree = []
    menu_map = {}
    for m in menus:
        item = {"id": m.id, "name": m.name, "parent_id": m.parent_id, "children": []}
        menu_map[m.id] = item
        if m.parent_id is None:
            tree.append(item)
    for m in menus:
        if m.parent_id and m.parent_id in menu_map:
            menu_map[m.parent_id]["children"].append(menu_map[m.id])
    return JsonResponse({"code": 0, "data": tree})


@login_required
@admin_required
def group_menus_api(request):
    group_id = request.GET.get("group_id", "")
    if not group_id:
        return JsonResponse({"code": 0, "data": []})
    ids = list(
        MenuGroup.objects.filter(group_id=group_id).values_list("menu_id", flat=True)
    )
    return JsonResponse({"code": 0, "data": ids})


@csrf_exempt
@login_required
@admin_required
def group_menus_save_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})

    group_id = data.get("group_id")
    menu_ids = data.get("menu_ids", [])
    if not group_id:
        return JsonResponse({"code": 400, "msg": "缺少group_id"})

    try:
        group = UserGroup.objects.get(id=group_id)
        MenuGroup.objects.filter(group=group).delete()
        for mid in menu_ids:
            MenuGroup.objects.create(group=group, menu_id=mid)
        return JsonResponse({"code": 0, "msg": "保存成功"})
    except UserGroup.DoesNotExist:
        return JsonResponse({"code": 404, "msg": "组不存在"})
