"""
系统管理：MySQL 平台用户
this: main/system_admin/platform_users.py
html: templates/system/users/platform_users.html
mysql: auth_user, main_userprofile, main_usergroup
mssql: USERS
route: /api/platform-users/list/, /api/platform-users/save/, /api/platform-users/archive-options/
permission: @login_required（+ @admin_required ）
note: 平台用户的增删改查；区分平台/档案/超管类型；档案用户 yhbh 只读
"""

import json
import logging
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from main.models import UserProfile, UserGroup, Menu, MenuGroup
from main.utils import _get_conn

logger = logging.getLogger(__name__)
DEFAULT_PWD = "12345abcde"


@login_required
def users_page(request):
    return render(request, "system/users/platform_users.html")


@login_required
def groups_page(request):
    return render(request, "system/users/platform_groups.html")


# ==================== 用户列表 ====================


@login_required
def user_list_api(request):
    keyword = request.GET.get("keyword", "").strip()
    group_id = request.GET.get("groupId", "").strip()
    is_active = request.GET.get("isActive", "").strip()
    bind_status = request.GET.get("bindStatus", "").strip()
    user_type = request.GET.get("userType", "").strip()
    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("pageSize", 20))

    users = User.objects.select_related("profile__group").order_by("-date_joined")

    if keyword:
        users = users.filter(
            Q(username__icontains=keyword)
            | Q(profile__real_name__icontains=keyword)
            | Q(email__icontains=keyword)
        )

    if group_id:
        users = users.filter(profile__group_id=group_id)

    if is_active == "1":
        users = users.filter(is_active=True)
    elif is_active == "0":
        users = users.filter(is_active=False)

    if bind_status == "bound":
        users = users.filter(profile__yhbh__isnull=False)
    elif bind_status == "unbound":
        users = users.filter(Q(profile__yhbh__isnull=True) | Q(profile__isnull=True))

    if user_type == "super":
        users = users.filter(is_superuser=True)
    elif user_type == "archive":
        users = users.filter(
            username__startswith="archive_", profile__yhbh__isnull=False
        )
    elif user_type == "platform":
        users = users.exclude(is_superuser=True).exclude(
            Q(username__startswith="archive_") & Q(profile__yhbh__isnull=False)
        )

    total = users.count()
    start = (page - 1) * page_size
    users = users[start : start + page_size]

    data = []
    for u in users:
        p = getattr(u, "profile", None)
        # 判断类型：archive_ 前缀 = 档案用户；is_superuser = 超管；其余 = 平台用户
        if u.is_superuser:
            type_ = "super"
        elif u.username.startswith("archive_"):
            type_ = "archive"
        else:
            type_ = "platform"

        data.append(
            {
                "id": u.id,
                "username": u.username,
                "email": u.email or "",
                "is_active": u.is_active,
                "is_superuser": u.is_superuser,
                "real_name": p.real_name if p else "",
                "group_id": p.group_id if p else None,
                "group_name": p.group.name if p and p.group else "",
                "yhbh": p.yhbh if p else None,
                "type": type_,
            }
        )
    return JsonResponse({"code": 0, "data": data, "total": total})


# ==================== 档案用户选项（给 yhbh 下拉用） ====================


@login_required
def archive_user_options_api(request):
    """给平台用户绑定 yhbh 用，返回 SQL Server USERS 列表"""
    keyword = request.GET.get("keyword", "").strip()
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        base_sql = """
            SELECT TOP 50 u.YHBH, u.USERID, u.YHMC, ISNULL(d.BMMC, '未分配') AS DEPT
            FROM USERS u
            LEFT JOIN DEPART d ON u.DEPARTID = d.BM
        """
        if keyword:
            cursor.execute(
                base_sql + " WHERE u.USERID LIKE ? OR u.YHMC LIKE ? ORDER BY u.YHBH",
                (f"%{keyword}%", f"%{keyword}%"),
            )
        else:
            cursor.execute(base_sql + " ORDER BY u.YHBH")
        cols = [col[0] for col in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
        cursor.close()
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        logger.error(f"archive_user_options_api 失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


# ==================== 用户保存 ====================


@login_required
@csrf_exempt
def user_save_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})

    action = data.get("action")
    try:
        if action == "add":
            username = data.get("username", "").strip()
            if not username:
                return JsonResponse({"code": 400, "msg": "用户名必填"})
            if username.startswith("archive_"):
                return JsonResponse(
                    {"code": 400, "msg": "用户名不能以 archive_ 开头（档案系统保留）"}
                )
            if User.objects.filter(username=username).exists():
                return JsonResponse({"code": 400, "msg": "用户名已存在"})

            email = data.get("email", "").strip()
            if email and User.objects.filter(email=email).exists():
                return JsonResponse({"code": 400, "msg": "邮箱已被使用"})

            user = User.objects.create_user(
                username=username, email=email, password=DEFAULT_PWD
            )
            profile, _ = UserProfile.objects.get_or_create(user=user)
            profile.real_name = data.get("real_name", "")
            gid = data.get("group_id")
            profile.group_id = gid if gid else None
            # yhbh 留空，由管理员后续在编辑里选
            profile.save()
            return JsonResponse(
                {"code": 0, "msg": "添加成功，初始密码: " + DEFAULT_PWD}
            )

        elif action == "update":
            user = User.objects.get(id=data.get("id"))
            profile, _ = UserProfile.objects.get_or_create(user=user)

            is_archive_account = user.username.startswith("archive_")

            if is_archive_account:
                # 档案用户的 yhbh 不可改，保持原值
                pass
            else:
                # 普通平台用户/超管：可改 yhbh
                new_yhbh = data.get("yhbh") or None
                if new_yhbh is not None:
                    try:
                        new_yhbh = int(new_yhbh)
                    except (ValueError, TypeError):
                        return JsonResponse({"code": 400, "msg": "档案编号必须是数字"})
                    conflict = (
                        UserProfile.objects.filter(yhbh=new_yhbh)
                        .exclude(user=user)
                        .exists()
                    )
                    if conflict:
                        return JsonResponse(
                            {
                                "code": 400,
                                "msg": f"档案编号 {new_yhbh} 已被其他用户绑定",
                            }
                        )
                profile.yhbh = new_yhbh

            user.is_active = data.get("is_active", user.is_active)
            user.save()

            profile.real_name = data.get("real_name", "")
            gid = data.get("group_id")
            profile.group_id = gid if gid else None
            profile.save()
            return JsonResponse({"code": 0, "msg": "保存成功"})

        elif action == "reset_pwd":
            user = User.objects.get(id=data.get("id"))
            if user.username.startswith("archive_"):
                return JsonResponse(
                    {
                        "code": 400,
                        "msg": "该用户的密码在档案系统维护，请在档案用户管理中重置",
                    }
                )
            user.set_password(DEFAULT_PWD)
            user.save()
            return JsonResponse({"code": 0, "msg": "密码已重置为 " + DEFAULT_PWD})

        return JsonResponse({"code": 400, "msg": "未知操作"})

    except User.DoesNotExist:
        return JsonResponse({"code": 404, "msg": "用户不存在"})
    except Exception as e:
        logger.error(f"user_save_api 失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


# ==================== 用户组 ====================


@login_required
def group_list_api(request):
    groups = list(UserGroup.objects.all().values("id", "name", "code", "description"))
    return JsonResponse({"code": 0, "data": groups})


@login_required
@csrf_exempt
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
def group_menus_api(request):
    group_id = request.GET.get("group_id", "")
    if not group_id:
        return JsonResponse({"code": 0, "data": []})
    ids = list(
        MenuGroup.objects.filter(group_id=group_id).values_list("menu_id", flat=True)
    )
    return JsonResponse({"code": 0, "data": ids})


@login_required
@csrf_exempt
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
