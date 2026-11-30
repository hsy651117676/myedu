"""
工具：权限装饰器
this: myedu/main/utils/decorators.py
note: archive_perm_required 支持 json_response 参数；_query_rsid_perm 参数化 jgqx，防 SQL 注入
"""

from functools import wraps

from main.cache import redis_cache as cache
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse


# ==================== 权限判断 ====================


def _is_admin(request):
    """判断是否管理员"""
    if request.user.is_superuser:
        return True
    try:
        profile = getattr(request.user, "profile", None)
        if profile and profile.group and profile.group.code == "admin":
            return True
    except Exception:
        pass
    archive_user = request.session.get("archive_user", {})
    if archive_user.get("is_admin"):
        return True
    return False


def _rsid_in_perm(rsid, archive_user):
    """检查 rsid 是否在权限范围内"""
    yhbh = archive_user.get("yhbh")
    if not yhbh:
        return False
    cache_key = f"perm:rsid:{yhbh}:{rsid}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    result = _query_rsid_perm(rsid, archive_user)
    cache.set(cache_key, result, 1800)
    return result


def _query_rsid_perm(rsid, archive_user):
    """查询数据库验证 rsid 权限"""
    from main.utils.db_utils import _get_conn

    # rsid 转 int，非法直接返回 False（防 SQL 注入/类型错误）
    try:
        rsid_int = int(rsid)
    except (ValueError, TypeError):
        return False

    depart_id = archive_user.get("depart_id")
    jgqx = archive_user.get("jgqx", "")
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        if jgqx:
            # 拆分 jgqx（逗号分隔的部门 ID），只保留数字，防 SQL 注入
            id_list = []
            for x in str(jgqx).split(","):
                x = x.strip()
                if x.isdigit():
                    id_list.append(int(x))
            if not id_list:
                return False
            placeholders = ",".join(["?"] * len(id_list))
            sql = (
                "SELECT COUNT(*) FROM USERS_DEPARTMENT "
                f"WHERE RSID=? AND DEPARTMENTID IN ({placeholders})"
            )
            cursor.execute(sql, [rsid_int] + id_list)
        elif depart_id:
            sql = (
                "SELECT COUNT(*) FROM USERS_DEPARTMENT WHERE RSID=? AND DEPARTMENTID=?"
            )
            cursor.execute(sql, (rsid_int, depart_id))
        else:
            return False
        return cursor.fetchone()[0] > 0
    except Exception:
        return False
    finally:
        if conn:
            conn.close()


# ==================== 装饰器 ====================


def archive_perm_required(view_func=None, *, json_response=False):
    """
    档案权限装饰器

    用法：
        # 页面（返回 HTML）
        @login_required
        @archive_perm_required
        def person_view(request): ...

        # AJAX 接口（返回 JSON）
        @login_required
        @archive_perm_required(json_response=True)
        def person_detail_api(request): ...
    """

    def decorator(func):
        @wraps(func)
        def wrapper(request, *args, **kwargs):
            if _is_admin(request):
                return func(request, *args, **kwargs)

            archive_user = request.session.get("archive_user", {})
            yhbh = archive_user.get("yhbh") or getattr(
                request.user.profile, "yhbh", None
            )

            if not yhbh:
                if json_response:
                    return JsonResponse({"code": 403, "msg": "无权限"})
                return render(request, "archives/no_permission.html")

            rsid = request.GET.get("rsid", "")
            if rsid and not _rsid_in_perm(rsid, archive_user):
                if json_response:
                    return JsonResponse({"code": 403, "msg": "无权限"})
                return render(request, "archives/no_permission.html")

            request.archive_yhbh = yhbh
            request.archive_user = archive_user
            return func(request, *args, **kwargs)

        return wrapper

    if view_func:
        return decorator(view_func)
    return decorator


def archive_user_required(view_func):
    """档案类用户（有 yhbh）才能访问"""

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        archive_user = request.session.get("archive_user", {})
        yhbh = archive_user.get("yhbh")
        if not yhbh:
            try:
                yhbh = request.user.profile.yhbh
            except Exception:
                yhbh = None
        if not yhbh:
            return JsonResponse({"code": 403, "msg": "非档案类用户，无权访问"})
        return view_func(request, *args, **kwargs)

    return wrapper


def admin_required(view_func):
    """管理员权限装饰器"""

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if _is_admin(request):
            return view_func(request, *args, **kwargs)
        return render(request, "archives/no_permission.html")

    return wrapper


def ajax_login_required(view_func):
    """AJAX请求登录检查"""

    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse(
                {"code": 401, "msg": "请先登录", "redirect": reverse("login")},
                status=401,
            )
        return view_func(request, *args, **kwargs)

    return wrapped_view


def login_required_top(view_func):
    """顶部窗口登录检查，iframe环境用"""

    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        if not request.user.is_authenticated:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse(
                    {"code": 401, "msg": "未登录", "redirect": reverse("login")},
                    status=401,
                )
            next_url = request.build_absolute_uri()
            login_url = f"{reverse('login')}?next={next_url}"
            return HttpResponseRedirect(login_url)
        return view_func(request, *args, **kwargs)

    return wrapped_view


def population_admin_required(view_func):
    """人口管理员或超管权限装饰器"""

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        # 1. 超管或 admin 直接放行
        if _is_admin(request):
            return view_func(request, *args, **kwargs)

        # 2. 检查是否属于人口管理员组
        try:
            profile = getattr(request.user, "profile", None)
            if profile and profile.group:
                # 根据你们实际的 UserGroup code 或 name 来判断
                if (
                    profile.group.code in ("pop_admin", "population_admin")
                    or "人口管理员" in profile.group.name
                ):
                    return view_func(request, *args, **kwargs)
        except Exception:
            pass

        # 3. 如果是 API 请求，返回 JSON；否则返回 HTML
        if request.headers.get(
            "X-Requested-With"
        ) == "XMLHttpRequest" or request.path.startswith("/population/api/"):
            return JsonResponse({"code": 403, "msg": "无权限：需人口管理员或超管"})

        # 如果有独立的无权限页面，可以指向它，这里简单返回 403
        return JsonResponse(
            {"code": 403, "msg": "无权限：需人口管理员或超管"}, status=403
        )

    return wrapper
