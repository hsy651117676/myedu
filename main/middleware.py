"""
this: main/middleware.py
html: （无，全局中间件）
mssql: （无，不直连库）
route: 全局，Django MIDDLEWARE 链
permission: （无）
note: 两个中间件 + 一个访问日志。
      IPRedirectMiddleware：内网 IP 访问统一 301 到 das.pzsjyj.top。
      LoginJumpMiddleware：iframe 环境下把 302 登录跳转改写成顶层跳转；C# 客户端走
      API_PREFIXES 的直接回 JSON 401，避免拿到 HTML 解析失败。
      ★ 全站访问日志在这里出，一行一条：方法 状态 耗时 姓名 IP 完整路径。
        静态资源(/static/、/media/)不记；2xx/3xx 不产生任何额外输出。
      ★ _display_name 三级兜底：session.archive_user.yhmc → profile.real_name → 账号名，
        结果回写 session，每会话只查一次库，匿名请求不写 session（避免产生空会话）。
      ★ _elapsed_ms 依赖 process_request 写入的 request._loginjump_start，
        该属性只做计时，不参与任何业务判断。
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
    """操作人姓名：档案用户取 session 的 yhmc，平台账号取 profile.real_name，兜底账号名。

    结果写回 session，每个会话只查一次库；匿名请求不写 session，避免产生大量空会话。
    """
    au = request.session.get("archive_user") or {}
    name = (au.get("yhmc") or "").strip()
    if name:
        return name

    cached = request.session.get("_display_name")
    if cached:
        return cached

    user = request.user
    name = ""
    if getattr(user, "is_authenticated", False):
        profile = getattr(user, "profile", None)
        name = ((getattr(profile, "real_name", "") if profile else "") or "").strip()
        if not name:
            name = user.get_username() or "匿名"
        request.session["_display_name"] = name

    return name or "匿名"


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
    # 访问日志不记录的路径（静态资源属于资源加载，不属于访问行为）
    LOG_SKIP_PREFIXES = ("/static/", "/media/")

    def __init__(self, get_response):
        super().__init__(get_response)
        self.login_url = reverse("login")

    @staticmethod
    def _log_path(request):
        """访问日志里的 URL：短的原样，超长的压缩参数值。

        GET 把整段文本塞进 query 时（如 identify-generate 的 JL01），
        get_full_path() 能到几千字符，一条日志就把终端缓冲区写满，
        所以超长时保留路径与短参数，长参数值只标长度。
        """
        path = request.get_full_path()
        if len(path) <= 160:
            return path
        parts = []
        for key, value in request.GET.items():
            if len(value) <= 24:
                parts.append("%s=%s" % (key, value))
            else:
                parts.append("%s=<%d字符>" % (key, len(value)))
        query = "&".join(parts)
        if query:
            return "%s?%s …(完整 %d 字符)" % (request.path, query, len(path))
        return "%s …(完整 %d 字符)" % (request.path, len(path))

    def process_request(self, request):
        # 仅用于耗时统计，不影响任何业务逻辑
        request._loginjump_start = time.monotonic()
        return None

    def process_response(self, request, response):
        # 访问日志：一条记录覆盖 谁 / 从哪 / 做了什么 / 结果 / 多久
        if not request.path.startswith(self.LOG_SKIP_PREFIXES):
            logger.info(
                "%s %s %.0fms %s %s %s",
                request.method,
                response.status_code,
                self._elapsed_ms(request),
                _display_name(request),
                _client_ip(request),
                self._log_path(request),
            )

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
                f"iframe登录跳转 name={_display_name(request)} "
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
        return (
            not request.user.is_authenticated
            and response.status_code == 302
            and response.get("Location", "").startswith(self.login_url)
        )

    def _create_iframe_redirect(self):
        html_content = (
            "<!DOCTYPE html>"
            "<html>"
            '<head><meta charset="utf-8"></head>'
            "<body>"
            "<script>"
            "if (window.top !== window.self) {"
            '  window.top.location.href = "' + self.login_url + '";'
            "} else {"
            '  window.location.href = "' + self.login_url + '";'
            "}"
            "</script>"
            "</body>"
            "</html>"
        )
        return HttpResponse(html_content, content_type="text/html; charset=utf-8")
