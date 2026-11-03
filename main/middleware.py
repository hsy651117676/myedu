"""
main/views/middleware.py
"""

from django.http import HttpResponse, HttpResponsePermanentRedirect
from django.utils.deprecation import MiddlewareMixin
from django.urls import reverse
import logging

logger = logging.getLogger(__name__)


class IPRedirectMiddleware(MiddlewareMixin):
    """把 IP 访问重定向到域名"""

    TARGET_DOMAIN = "das.pzsjyj.top"
    REDIRECT_IPS = ["192.168.16.100", "192.168.18.100"]

    def process_request(self, request):
        host = request.get_host().split(":")[0]
        if host in self.REDIRECT_IPS:
            new_url = f"https://{self.TARGET_DOMAIN}{request.get_full_path()}"
            logger.info(f"IP 访问重定向: {host} -> {self.TARGET_DOMAIN}")
            return HttpResponsePermanentRedirect(new_url)
        return None


class LoginJumpMiddleware(MiddlewareMixin):
    """处理iframe环境下的登录跳转"""

    EXCLUDED_PATHS = ["/login/", "/register/", "/forgot-pwd/", "/captcha/"]
    EXCLUDED_PREFIXES = ["/tools/api/media/play/", "/tools/api/media/cover/"]

    def __init__(self, get_response):
        super().__init__(get_response)
        self.login_url = reverse("login")

    def process_response(self, request, response):
        if request.path in self.EXCLUDED_PATHS:
            return response
        for prefix in self.EXCLUDED_PREFIXES:
            if request.path.startswith(prefix):
                return response

        if self._should_redirect_to_login(request, response):
            logger.info(f"为用户 {request.user} 执行iframe登录跳转")
            return self._create_iframe_redirect()

        return response

    def _should_redirect_to_login(self, request, response):
        result = (
            not request.user.is_authenticated
            and response.status_code == 302
            and response.get("Location", "").startswith(self.login_url)
        )
        logger.info(
            f"should_redirect: user_authenticated={request.user.is_authenticated}, "
            f"status={response.status_code}, location={response.get('Location', '')}, "
            f"result={result}, path={request.path}"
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
