"""
main/middleware.py
"""

import time
from django.http import HttpResponse, HttpResponsePermanentRedirect, JsonResponse
from django.utils.deprecation import MiddlewareMixin
from django.urls import reverse
import logging

logger = logging.getLogger(__name__)


def _client_ip(request):
    """获取真实客户端 IP：优先 X-Forwarded-For 首段，回退 X-Real-IP，再回退 REMOTE_ADDR"""
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    x_real_ip = request.META.get("HTTP_X_REAL_IP")
    if x_real_ip:
        return x_real_ip.strip()
    return request.META.get("REMOTE_ADDR", "-")


def _display_name(request):
    """从 session 取档案用户真实姓名，取不到回退 '-'（零 DB 查询）"""
    return request.session.get("archive_user", {}).get("yhmc") or "-"


class IPRedirectMiddleware(MiddlewareMixin):
    """把 IP 访问重定向到域名"""

    TARGET_DOMAIN = "das.pzsjyj.top"
    REDIRECT_IPS = ["192.168.16.100", "192.168.17.100", "192.168.18.100"]

    def process_request(self, request):
        host = request.get_host().split(":")[0]
        if host in self.REDIRECT_IPS:
            new_url = f"https://{self.TARGET_DOMAIN}{request.get_full_path()}"
            logger.info(
                f"IP 访问重定向 ip={_client_ip(request)} "
                f"method={request.method} path={request.get_full_path()}"
            )
            return HttpResponsePermanentRedirect(new_url)
        return None


class LoginJumpMiddleware(MiddlewareMixin):
    """处理 iframe 环境下的登录跳转 + C# API 客户端 401 响应"""

    EXCLUDED_PATHS = ["/login/", "/register/", "/forgot-pwd/", "/captcha/"]
    EXCLUDED_PREFIXES = ["/tools/api/media/play/", "/tools/api/media/cover/"]
    # C# 客户端调用的路径：未认证时返回 JSON 401，不转 iframe HTML
    API_PREFIXES = ["/api/", "/components/", "/archives/image/api/"]

    def __init__(self, get_response):
        super().__init__(get_response)
        self.login_url = reverse("login")

    def process_request(self, request):
        # 仅用于耗时统计，不影响任何业务逻辑
        request._loginjump_start = time.monotonic()
        return None

    def process_response(self, request, response):
        if request.path in self.EXCLUDED_PATHS:
            return response
        for prefix in self.EXCLUDED_PREFIXES:
            if request.path.startswith(prefix):
                return response

        # C# 等 API 客户端：返回 JSON 401，避免拿到 HTML 解析失败
        if any(request.path.startswith(p) for p in self.API_PREFIXES):
            if not request.user.is_authenticated and response.status_code == 302:
                return JsonResponse(
                    {"code": 401, "msg": "未登录或登录已过期"}, status=401
                )
            return response

        if self._should_redirect_to_login(request, response):
            logger.info(
                f"为用户 {request.user} 执行iframe登录跳转 "
                f"name={_display_name(request)} "
                f"ip={_client_ip(request)} method={request.method} "
                f"path={request.get_full_path()} "
                f"elapsed={self._elapsed_ms(request):.1f}ms"
            )
            return self._create_iframe_redirect()

        return response

    def _elapsed_ms(self, request):
        start = getattr(request, "_loginjump_start", None)
        if start is None:
            return 0.0
        return (time.monotonic() - start) * 1000.0

    def _should_redirect_to_login(self, request, response):
        result = (
            not request.user.is_authenticated
            and response.status_code == 302
            and response.get("Location", "").startswith(self.login_url)
        )
        logger.info(
            f"should_redirect: user={request.user}, "
            f"name={_display_name(request)}, "
            f"user_authenticated={request.user.is_authenticated}, "
            f"status={response.status_code}, location={response.get('Location', '')}, "
            f"result={result}, path={request.path}, "
            f"ip={_client_ip(request)}, method={request.method}, "
            f"elapsed={self._elapsed_ms(request):.1f}ms"
        )
        return result

    def _create_iframe_redirect(self):
        html_content = (
            "<!DOCTYPE html>"
            "<html>"
            '<head><meta charset="utf-8"></head>'
            "<body>"
            "<script>"
            "if (window.top !== window.self) {"
            '    window.top.location.href = "' + self.login_url + '";'
            "} else {"
            '    window.location.href = "' + self.login_url + '";'
            "}"
            "</script>"
            "</body>"
            "</html>"
        )
        return HttpResponse(html_content, content_type="text/html; charset=utf-8")
