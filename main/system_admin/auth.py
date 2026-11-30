"""
 权限认证
this:myedu/main/system_admin/auth.py
note:
"""

from django.shortcuts import render, redirect
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib import messages
from django.http import JsonResponse, HttpResponse
from django.views.decorators.http import require_POST, require_http_methods
from django.views.decorators.csrf import ensure_csrf_cookie, csrf_exempt
from django.core.mail import send_mail
from django.conf import settings
from main.cache import redis_cache as cache
import random
import string
import json
import logging
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
from main.models import UserProfile
from main.utils import _get_conn

logger = logging.getLogger(__name__)


# ==================== 配置（统一从 settings 读取） ====================

MAX_LOGIN_ATTEMPTS = settings.LOGIN_LIMIT["max_attempts"]
LOGIN_LOCKOUT_TIME = settings.LOGIN_LIMIT["lockout_time"]
CODE_EXPIRE_TIME = settings.EMAIL_LIMIT["code_expire"]
SEND_INTERVAL = settings.EMAIL_LIMIT["send_interval"]
CAPTCHA_LENGTH = settings.CAPTCHA["length"]
CAPTCHA_EXPIRE_TIME = settings.CAPTCHA.get("expire_time", 300)
CHANGE_PWD_MAX_ATTEMPTS = 3


# ==================== 工具函数 ====================


def _client_ip(request):
    """取真实客户端 IP，兼容反代"""
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "")


def _check_captcha(request, input_code):
    """校验图形验证码：cache 优先（带 TTL），session 兜底"""
    input_code = (input_code or "").upper()
    session_key = request.session.session_key or ""
    cache_key = f"captcha_{session_key}"
    expected = cache.get(cache_key) or request.session.get("captcha", "")
    cache.delete(cache_key)
    request.session.pop("captcha", None)
    return bool(expected) and input_code == expected


# ==================== 验证码 ====================


def generate_captcha(request):
    img = Image.new("RGB", (180, 60), color=(240, 240, 240))
    draw = ImageDraw.Draw(img)

    code = "".join(random.choices("2346789ABCDEFGHJKLMNPQRTUVWXYZ", k=CAPTCHA_LENGTH))
    if not request.session.session_key:
        request.session.save()
    cache.set(f"captcha_{request.session.session_key}", code, CAPTCHA_EXPIRE_TIME)
    request.session["captcha"] = code

    try:
        font = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 36
        )
    except Exception:
        font = ImageFont.load_default()

    for i, char in enumerate(code):
        x = 15 + i * 40
        y = 10
        color = (random.randint(0, 80), random.randint(0, 80), random.randint(0, 80))
        draw.text((x, y), char, font=font, fill=color)

    for _ in range(3):
        x1, y1 = random.randint(0, 60), random.randint(0, 60)
        x2, y2 = random.randint(120, 180), random.randint(0, 60)
        draw.line((x1, y1, x2, y2), fill=(200, 200, 200), width=1)

    buf = BytesIO()
    img.save(buf, "PNG")
    return HttpResponse(buf.getvalue(), content_type="image/png")


# ==================== 登录 ====================


@ensure_csrf_cookie
def login_view(request):
    """登录视图（浏览器表单）"""
    if request.user.is_authenticated:
        return redirect("home")

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        captcha = request.POST.get("captcha", "")
        is_archive_user = request.POST.get("is_archive_user", "0") == "1"

        if not _check_captcha(request, captcha):
            messages.error(request, "验证码错误")
            return render(request, "auth/login.html")

        if is_archive_user:
            client_ip = _client_ip(request)
            if not client_ip.startswith("192.168.") and client_ip != "127.0.0.1":
                messages.error(request, "档案系统仅限内网登录")
                return render(request, "auth/login.html")

        client_ip = _client_ip(request)
        lock_key_user = f"login_lock_{username}"
        lock_key_ip = f"login_lock_ip_{client_ip}"
        if cache.get(lock_key_user) or cache.get(lock_key_ip):
            messages.error(
                request, f"账户已锁定，请{LOGIN_LOCKOUT_TIME // 60}分钟后再试"
            )
            return render(request, "auth/login.html")

        user = authenticate(
            request,
            username=username,
            password=password,
            is_archive_user=is_archive_user,
        )

        if user is None:
            attempts_key = f"login_attempts_{username}"
            attempts = cache.get(attempts_key, 0) + 1
            cache.set(attempts_key, attempts, LOGIN_LOCKOUT_TIME)

            if attempts >= MAX_LOGIN_ATTEMPTS:
                cache.set(lock_key_user, True, LOGIN_LOCKOUT_TIME)
                cache.set(lock_key_ip, True, LOGIN_LOCKOUT_TIME)
                logger.warning(f"用户 {username} 登录尝试次数过多，已锁定")
                messages.error(
                    request, f"错误次数过多，请{LOGIN_LOCKOUT_TIME // 60}分钟后再试"
                )
            else:
                remaining = MAX_LOGIN_ATTEMPTS - attempts
                messages.error(
                    request,
                    f"用户名或密码错误，还剩 {remaining}/{MAX_LOGIN_ATTEMPTS} 次机会",
                )

            return render(request, "auth/login.html")

        cache.delete(f"login_attempts_{username}")
        cache.delete(lock_key_user)
        cache.delete(lock_key_ip)
        login(request, user)

        if not is_archive_user:
            try:
                profile = user.profile
                if profile.yhbh:
                    _sync_archive_session(request, profile.yhbh)
            except Exception:
                pass

        logger.info(f"用户 {username} 登录成功")
        next_url = request.GET.get("next", "")
        if next_url and next_url.startswith("/"):
            return redirect(next_url)
        return redirect("home")

    return render(request, "auth/login.html")


def _sync_archive_session(request, yhbh):
    """外网已绑定用户同步档案信息到 session"""
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT YHMC, DEPARTID, JGQX, ZW, DOORSTR, HANDSTR FROM USERS WHERE YHBH = ?",
            (yhbh,),
        )
        row = cursor.fetchone()
        if row:
            request.session["archive_user"] = {
                "yhbh": yhbh,
                "yhmc": row[0] or "",
                "depart_id": row[1],
                "jgqx": row[2] or "",
                "zw": row[3] or "",
                "doorstr": row[4] or "",
                "handstr": row[5] or "",
            }
        cursor.close()
    except Exception as e:
        logger.error(f"同步档案session失败: {e}")
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


# ==================== 注册 ====================


@require_POST
def send_email_code(request):
    """发送注册验证码"""
    email = request.POST.get("email", "").strip()

    if not email:
        return JsonResponse({"code": 400, "msg": "请输入邮箱"})
    if User.objects.filter(email=email).exists():
        return JsonResponse({"code": 400, "msg": "该邮箱已被注册"})

    send_key = f"email_code_send_{email}"
    if cache.get(send_key):
        return JsonResponse(
            {"code": 400, "msg": f"发送频繁，请{SEND_INTERVAL}秒后再试"}
        )

    code = "".join(random.choices(string.digits, k=6))
    cache.set(f"register_code_{email}", code, CODE_EXPIRE_TIME)
    cache.set(send_key, True, SEND_INTERVAL)

    try:
        send_mail(
            "注册验证码",
            f"您的验证码是: {code}\n有效期{CODE_EXPIRE_TIME // 60}分钟。",
            settings.DEFAULT_FROM_EMAIL,
            [email],
            fail_silently=False,
        )
        logger.info(f"注册验证码: {code}")
        return JsonResponse({"code": 200, "msg": "验证码已发送"})
    except Exception as e:
        logger.error(f"邮件发送失败: {e}")
        cache.delete(f"register_code_{email}")
        cache.delete(send_key)
        return JsonResponse({"code": 500, "msg": f"发送失败: {str(e)}"})


def register_view(request):
    """用户注册"""
    if request.method == "GET":
        return render(request, "auth/register.html")

    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"code": 400, "msg": "请求数据格式错误"})

    username = data.get("username", "").strip()
    email = data.get("email", "").strip()
    password1 = data.get("password1", "").strip()
    password2 = data.get("password2", "").strip()
    code = data.get("code", "").strip()

    if not username:
        return JsonResponse({"code": 400, "msg": "请输入用户名"})
    if not email:
        return JsonResponse({"code": 400, "msg": "请输入邮箱"})
    if len(password1) < 6:
        return JsonResponse({"code": 400, "msg": "密码长度不能少于6位"})
    if password1 != password2:
        return JsonResponse({"code": 400, "msg": "两次密码不一致"})
    if User.objects.filter(username=username).exists():
        return JsonResponse({"code": 400, "msg": "用户名已存在"})
    if User.objects.filter(email=email).exists():
        return JsonResponse({"code": 400, "msg": "该邮箱已被注册"})
    if not code:
        return JsonResponse({"code": 400, "msg": "请输入验证码"})

    stored_code = cache.get(f"register_code_{email}")
    if not stored_code or stored_code != code:
        return JsonResponse({"code": 400, "msg": "验证码错误或已过期"})

    try:
        user = User.objects.create_user(
            username=username, email=email, password=password1
        )
        UserProfile.objects.get_or_create(user=user)
        cache.delete(f"register_code_{email}")
        logger.info(f"新用户注册成功: {username}")
        return JsonResponse({"code": 200, "msg": "注册成功"})
    except Exception as e:
        logger.error(f"注册失败: {e}")
        return JsonResponse({"code": 500, "msg": "注册失败，请稍后重试"})


# ==================== 密码重置 ====================


@require_POST
def send_reset_code(request):
    """发送密码重置验证码"""
    username = request.POST.get("username", "").strip()
    email = request.POST.get("email", "").strip()

    if not username or not email:
        return JsonResponse({"code": 400, "msg": "请输入用户名和邮箱"})

    try:
        user = User.objects.get(username=username)
    except User.DoesNotExist:
        return JsonResponse({"code": 400, "msg": "用户名不存在"})

    if user.email != email:
        return JsonResponse({"code": 400, "msg": "用户名与邮箱不匹配"})

    send_key = f"reset_send_{email}"
    if cache.get(send_key):
        return JsonResponse(
            {"code": 400, "msg": f"发送频繁，请{SEND_INTERVAL}秒后再试"}
        )

    code = "".join(random.choices(string.digits, k=6))
    cache.set(f"reset_code_{email}", code, CODE_EXPIRE_TIME)
    cache.set(send_key, True, SEND_INTERVAL)

    try:
        send_mail(
            "密码重置验证码",
            f"您的重置验证码: {code}\n有效期{CODE_EXPIRE_TIME // 60}分钟。",
            settings.DEFAULT_FROM_EMAIL,
            [email],
            fail_silently=False,
        )
        logger.info(f"重置验证码: {code}")
        return JsonResponse({"code": 200, "msg": "验证码已发送"})
    except Exception as e:
        logger.error(f"邮件发送失败: {e}")
        cache.delete(f"reset_code_{email}")
        cache.delete(send_key)
        return JsonResponse({"code": 500, "msg": f"发送失败: {str(e)}"})


def forgot_pwd_view(request):
    """忘记密码"""
    if request.method == "GET":
        return render(request, "auth/forgot_pwd.html")

    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"code": 400, "msg": "请求数据格式错误"})

    username = data.get("username", "").strip()
    email = data.get("email", "").strip()
    code = data.get("code", "").strip()
    password1 = data.get("password1", "").strip()
    password2 = data.get("password2", "").strip()

    if not username:
        return JsonResponse({"code": 400, "msg": "请输入用户名"})
    if not email:
        return JsonResponse({"code": 400, "msg": "请输入邮箱"})

    try:
        user = User.objects.get(username=username)
    except User.DoesNotExist:
        return JsonResponse({"code": 400, "msg": "用户名不存在"})

    if user.email != email:
        return JsonResponse({"code": 400, "msg": "用户名与邮箱不匹配"})

    if not code:
        return JsonResponse({"code": 400, "msg": "请输入验证码"})
    if len(password1) < 6:
        return JsonResponse({"code": 400, "msg": "密码长度不能少于6位"})
    if password1 != password2:
        return JsonResponse({"code": 400, "msg": "两次密码不一致"})

    stored_code = cache.get(f"reset_code_{email}")
    if not stored_code or stored_code != code:
        return JsonResponse({"code": 400, "msg": "验证码错误或已过期"})

    try:
        user.set_password(password1)
        user.save()
        cache.delete(f"reset_code_{email}")
        logger.info(f"用户 {username} 密码重置成功")
        return JsonResponse({"code": 200, "msg": "密码重置成功"})
    except Exception as e:
        logger.error(f"密码重置失败: {e}")
        return JsonResponse({"code": 500, "msg": "重置失败，请稍后重试"})


# ==================== 用户操作 ====================


@login_required
def logout_view(request):
    """退出登录"""
    username = request.user.username
    logout(request)
    logger.info(f"用户 {username} 退出登录")
    return redirect("login")


@login_required
@require_http_methods(["GET", "POST"])
def change_pwd(request):
    """修改密码"""
    if request.method == "GET":
        return render(request, "auth/change_pwd.html")

    old_pwd = request.POST.get("old_pwd", "")
    new_pwd1 = request.POST.get("new_pwd1", "")
    new_pwd2 = request.POST.get("new_pwd2", "")

    lock_key = f"change_pwd_lock_{request.user.id}"
    if cache.get(lock_key):
        return JsonResponse(
            {
                "code": 429,
                "msg": f"操作过于频繁，请{LOGIN_LOCKOUT_TIME // 60}分钟后再试",
            }
        )

    if not request.user.check_password(old_pwd):
        attempts = cache.get(f"pwd_attempts_{request.user.id}", 0) + 1
        cache.set(f"pwd_attempts_{request.user.id}", attempts, LOGIN_LOCKOUT_TIME)
        if attempts >= CHANGE_PWD_MAX_ATTEMPTS:
            cache.set(lock_key, True, LOGIN_LOCKOUT_TIME)
            return JsonResponse(
                {
                    "code": 429,
                    "msg": f"错误次数过多，请{LOGIN_LOCKOUT_TIME // 60}分钟后再试",
                }
            )
        return JsonResponse(
            {
                "code": 400,
                "msg": f"旧密码错误，剩余 {CHANGE_PWD_MAX_ATTEMPTS - attempts} 次机会",
            }
        )

    if len(new_pwd1) < 6:
        return JsonResponse({"code": 400, "msg": "密码长度不能少于6位"})
    if new_pwd1 != new_pwd2:
        return JsonResponse({"code": 400, "msg": "两次密码不一致"})
    if old_pwd == new_pwd1:
        return JsonResponse({"code": 400, "msg": "新密码不能与旧密码相同"})

    try:
        request.user.set_password(new_pwd1)
        request.user.save()
        update_session_auth_hash(request, request.user)
        cache.delete(f"pwd_attempts_{request.user.id}")
        logger.info(f"用户 {request.user.username} 修改密码成功")
        return JsonResponse({"code": 200, "msg": "密码修改成功"})
    except Exception as e:
        logger.error(f"密码修改失败: {e}")
        return JsonResponse({"code": 500, "msg": "修改失败，请稍后重试"})


@login_required
@require_http_methods(["GET", "POST"])
def base_info_view(request):
    """用户基本信息管理"""
    profile, _ = UserProfile.objects.get_or_create(user=request.user)

    if request.method == "GET":
        return render(request, "auth/base_info.html", {"profile": profile})

    try:
        data = json.loads(request.body)
        profile.real_name = data.get("real_name", "").strip()
        profile.phone = data.get("phone", "").strip()
        # 空串转 None，避免 id_card unique=True 时空串唯一冲突
        raw_id = data.get("id_card", "").strip()
        profile.id_card = raw_id if raw_id else None
        profile.address = data.get("address", "").strip()
        profile.full_clean()
        profile.save()
        return JsonResponse({"code": 200, "msg": "保存成功"})
    except json.JSONDecodeError:
        return JsonResponse({"code": 400, "msg": "数据格式错误"})
    except Exception as e:
        logger.error(f"保存用户信息失败: {e}")
        return JsonResponse({"code": 400, "msg": str(e)})


@csrf_exempt
@require_POST
def login_api(request):
    """档案用户登录 API（供 C# 客户端调用，无 CSRF token，必须保留 csrf_exempt）"""
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"code": 400, "msg": "数据格式错误"})

    username = data.get("username", "").strip()
    password = data.get("password", "")

    if not username or not password:
        return JsonResponse({"code": 400, "msg": "请输入账号和密码"})

    # 内网限制（与 login_view 一致）
    client_ip = _client_ip(request)
    if not client_ip.startswith("192.168.") and client_ip != "127.0.0.1":
        return JsonResponse({"code": 403, "msg": "档案系统仅限内网登录"})

    # 锁定检查（与 login_view 共用 key，防绕过）
    lock_key_user = f"login_lock_{username}"
    lock_key_ip = f"login_lock_ip_{client_ip}"
    if cache.get(lock_key_user) or cache.get(lock_key_ip):
        return JsonResponse(
            {"code": 429, "msg": f"账户已锁定，请{LOGIN_LOCKOUT_TIME // 60}分钟后再试"}
        )

    user = authenticate(
        request, username=username, password=password, is_archive_user=True
    )
    if user:
        cache.delete(f"login_attempts_{username}")
        cache.delete(lock_key_user)
        cache.delete(lock_key_ip)
        login(request, user)
        return JsonResponse({"code": 0, "msg": "登录成功"})

    # 失败计数（与 login_view 共用 key）
    attempts_key = f"login_attempts_{username}"
    attempts = cache.get(attempts_key, 0) + 1
    cache.set(attempts_key, attempts, LOGIN_LOCKOUT_TIME)
    if attempts >= MAX_LOGIN_ATTEMPTS:
        cache.set(lock_key_user, True, LOGIN_LOCKOUT_TIME)
        cache.set(lock_key_ip, True, LOGIN_LOCKOUT_TIME)
        logger.warning(f"API 用户 {username} 登录尝试次数过多，已锁定")
        return JsonResponse(
            {
                "code": 429,
                "msg": f"错误次数过多，请{LOGIN_LOCKOUT_TIME // 60}分钟后再试",
            }
        )
    return JsonResponse({"code": 401, "msg": "账号或密码错误"})
