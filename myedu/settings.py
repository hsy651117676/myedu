# myedu/settings.py
import os
from pathlib import Path

# ============================================================================
# 一、基础路径 & 凭据加载
# ============================================================================
BASE_DIR = Path(__file__).resolve().parent.parent


def load_credentials(config_path="/etc/myedu/credentials.conf"):
    """从配置文件加载凭据到环境变量"""
    config_file = Path(config_path)

    if config_file.exists():
        with open(config_file, "r") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip())


# 加载凭据（必须在所有 os.environ.get 之前执行）
load_credentials()

# ============================================================================
# OCR GPU 绑定：EasyOCR 用 P4，P40 留给 Qwen（strata.service）
# CUDA 索引与 nvidia-smi 相反：CUDA 0=P40，1=P4。
# 实测： ""  → 看不到任何卡（默认枚举失败） "0" → P40（被 strata 占满，OOM） "1" → P4 （8G，EasyOCR 用）
# 必须显式设为 "1"，不能省略。须在 import torch/easyocr 之前设置。
# 注：Qwen 为外部服务，web 进程不加载 torch，此变量只影响 EasyOCR。
# ============================================================================
os.environ.setdefault("CUDA_VISIBLE_DEVICES", "1")
# 档案AI（Strata 大模型服务配置）
ARCHIVE_AI = {
    "BASE_URL": "http://127.0.0.1:8080/v1/chat/completions",
    "MODEL_NAME": "qwen3.8-flash-next",
    "TEMPERATURE": 0.2,
    "REASONING_BUDGET_TOKENS": 30,
    "TIMEOUT": 120,
    "API_KEY": os.getenv("STRATA_API_KEY", ""),
}

# ============================================================================
# 二、核心配置（密钥、调试、域名、登录跳转）
# ============================================================================
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    import secrets

    SECRET_KEY = secrets.token_urlsafe(50)
    # 生产环境缺失 SECRET_KEY 直接失败，避免随机密钥导致全员掉登录
    if os.environ.get("DJANGO_DEBUG", "True").lower() != "true":
        raise RuntimeError(
            "DJANGO_SECRET_KEY 未配置，生产环境禁止随机生成，请检查 /etc/myedu/credentials.conf"
        )

DEBUG = os.environ.get("DJANGO_DEBUG", "True").lower() == "true"

ALLOWED_HOSTS = [
    "localhost",
    "127.0.0.1",
    "192.168.16.100",
    "192.168.17.100",
    "192.168.18.100",
    "das.pzsjyj.top",
]

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"


# ============================================================================
# 三、档案扫描图像配置
# ============================================================================
SCAN_IMAGE_BASE_DIR = "/mnt/raid10/das_images"
SCAN_PDF_OUTPUT_DIR = "/mnt/raid10/das_images/PERSON"
MEDIA_BASE_DIR = "/mnt/media"  # 音乐库（mediaplayer 专用，非 Django MEDIA_ROOT）
MEDIA_MUSIC_DIR = "/mnt/media"  # 新名：与 MEDIA_ROOT 区分，mediaplayer 改读此键
# 媒体直发：nginx 用 sendfile 发送，Django 只返回内部跳转头。
# 留空则退回 Python 流式发送（runserver 调试就是这种状态）。
MEDIA_X_ACCEL_PREFIX = os.environ.get("MEDIA_X_ACCEL_PREFIX", "") or ""
MEDIA_X_ACCEL_DL_PREFIX = os.environ.get("MEDIA_X_ACCEL_DL_PREFIX", "") or ""

SCAN_IMAGE_TYPES = {
    "YS": "原始图像",
    "GQ": "高清图像",
}

SCAN_AES_KEY = os.environ.get("SCAN_AES_KEY")
if SCAN_AES_KEY:
    SCAN_AES_KEY = SCAN_AES_KEY.encode().ljust(16, b"\x00")[:16]
else:
    raise RuntimeError("SCAN_AES_KEY 未配置，请检查 /etc/myedu/credentials.conf")

SCAN_PDF_PAGE_SIZE = "A4"
SCAN_PDF_VERTICAL = True
SCAN_PDF_MARGIN_UP = 1
SCAN_PDF_MARGIN_DOWN = 1
SCAN_PDF_MARGIN_LEFT = 1
SCAN_PDF_MARGIN_RIGHT = 1
SCAN_PDF_DPI = 150
SCAN_PDF_JPEG_QUALITY = 85


# ============================================================================
# 四、安全配置（Cookie / CSRF / HSTS / 认证后端）
#  说明：SSL/HSTS 相关仅在 if not DEBUG 下生效，集中在此段，删除原第十五段重复
#  修复：SECURE_PROXY_SSL_HEADER / USE_X_FORWARDED_HOST 移出 if not DEBUG
#        nginx 用 http 回源到 gunicorn，若不认 X-Forwarded-Proto，
#        Django 会把 https 请求判定为 http，导致 CSRF 的 Origin 校验失败（403）
# ============================================================================
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True

if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True

SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_AGE = 60 * 60 * 8
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

X_FRAME_OPTIONS = "SAMEORIGIN"
# 为 iframe 嵌入（LoginJumpMiddleware）有意关闭 COOP，保留注释说明原因
SECURE_CROSS_ORIGIN_OPENER_POLICY = None

CSRF_TRUSTED_ORIGINS = [
    "https://das.pzsjyj.top",  # 新增：IPRedirectMiddleware 301 目标域名
    "https://das.pzsjyj.top:55443",  # 修复：nginx 对外端口，必须带端口
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]

AUTHENTICATION_BACKENDS = [
    "main.backends.ArchiveAuthBackend",
    "django.contrib.auth.backends.ModelBackend",
]


# ============================================================================
# 五、应用 & 中间件
# ============================================================================
INSTALLED_APPS = [
    "simpleui",
    "sslserver",
    "django_extensions",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "main",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "main.middleware.IPRedirectMiddleware",
    "main.middleware.LoginJumpMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "myedu.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "myedu.wsgi.application"


# ============================================================================
# 六、数据库
# ============================================================================
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": os.environ.get("DB_NAME", "myedu"),
        "USER": os.environ.get("DB_USER", "root"),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""),
        "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("DB_PORT", "3306"),
        "OPTIONS": {
            "charset": "utf8mb4",
            "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
        },
        "CONN_MAX_AGE": 600,
        "CONN_HEALTH_CHECKS": True,
    }
}

# 外部库：人口库（SQL Server）
POPULATION_DB = {
    "DRIVER": "ODBC Driver 18 for SQL Server",
    "SERVER": "127.0.0.1",
    "PORT": "1433",
    "DATABASE": os.environ.get("POP_DB_NAME", "rs_new"),
    "UID": os.environ.get("POP_DB_USER", "sa"),
    "PWD": os.environ.get("POP_DB_PASSWORD", ""),
    "Encrypt": "Optional",
    "TrustServerCertificate": "Yes",
}

# 外部库：档案库（SQL Server），与人口库同实例同 sa 密码，有意复用 POP_DB_PASSWORD
ARCHIVES_DB = {
    "DRIVER": "ODBC Driver 18 for SQL Server",
    "SERVER": "127.0.0.1",
    "PORT": "1433",
    "DATABASE": "rs_new",
    "UID": "sa",
    "PWD": os.environ.get("POP_DB_PASSWORD", ""),
    "Encrypt": "Optional",
    "TrustServerCertificate": "Yes",
}


# ============================================================================
# 七、密码验证 & 哈希
# ============================================================================
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
]

# ============================================================================
# 八、缓存 & Session
#  - 业务缓存 alias: "redis_cache"（全项目通过 main.cache 取用）
#  - Session alias:  "session"（独立 db1 + 独立 KEY_PREFIX，避免与业务缓存串号）
#  - Django 强制要求存在 "default"，这里让它复用 redis_cache 同一份配置
# ============================================================================
_REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
_REDIS_PASSWORD = os.environ.get("REDIS_PASSWORD", "")

# Session 默认走 db1；可用 REDIS_SESSION_URL 显式覆盖
_REDIS_SESSION_URL = os.environ.get(
    "REDIS_SESSION_URL", _REDIS_URL.replace("/0", "/1", 1)
)

# 连接池参数（socket 超时必须放在 CONNECTION_POOL_KWARGS 里才会透传给 redis-py）
_REDIS_POOL_KWARGS = {
    "max_connections": 100,
    "retry_on_timeout": True,
    "socket_connect_timeout": 5,
    "socket_timeout": 5,
}

_REDIS_CACHE_CFG = {
    "BACKEND": "django_redis.cache.RedisCache",
    "LOCATION": _REDIS_URL,
    "OPTIONS": {
        "CLIENT_CLASS": "django_redis.client.DefaultClient",
        "CONNECTION_POOL_KWARGS": _REDIS_POOL_KWARGS,
        "PASSWORD": _REDIS_PASSWORD,
    },
    "KEY_PREFIX": "myedu",
    "TIMEOUT": 300,
}

CACHES = {
    "redis_cache": _REDIS_CACHE_CFG,
    "session": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": _REDIS_SESSION_URL,
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "CONNECTION_POOL_KWARGS": _REDIS_POOL_KWARGS,
            "PASSWORD": _REDIS_PASSWORD,
        },
        "KEY_PREFIX": "myedu_session",
        "TIMEOUT": 60 * 60 * 8,  # 与 SESSION_COOKIE_AGE 对齐
    },
}

# Django 系统检查强制要求存在 "default"（caches.E001）。
# 业务代码统一用 redis_cache；default 仅作为框架兜底，复用同一份配置。
CACHES["default"] = CACHES["redis_cache"]

SESSION_ENGINE = "django.contrib.sessions.backends.cache"
SESSION_CACHE_ALIAS = "session"

# ============================================================================
# 九、邮件
# ============================================================================
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = os.environ.get("EMAIL_HOST", "smtp.qq.com")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", 465))
EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL", "True").lower() == "true"
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "False").lower() == "true"
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = EMAIL_HOST_USER
EMAIL_TIMEOUT = 30


# ============================================================================
# 十、国际化
# ============================================================================
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
# USE_L10N 已在 Django 5.0 移除，删除
USE_TZ = True


# ============================================================================
# 十一、静态文件 & 媒体文件
#  P0-2 修复：Django 5.1+ 用 STORAGES 替代 STATICFILES_STORAGE
# ============================================================================
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "static_collect"
STATICFILES_DIRS = [BASE_DIR / "static"]

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"  # 导出文件用（media/exports），非上传目录

STORAGES = {
    "staticfiles": {
        "BACKEND": (
            "myedu.storage.LooseManifestStaticFilesStorage"  # 自定义
            if not DEBUG
            else "django.contrib.staticfiles.storage.StaticFilesStorage"
        )
    },
}

# ============================================================================
# 十二、SimpleUI 后台
# ============================================================================
SIMPLEUI_HOME_INFO = False
SIMPLEUI_ANALYSIS = False
SIMPLEUI_STATIC_OFFLINE = True
SIMPLEUI_LOADING = False
SIMPLEUI_CONFIG = {"system_keep": False, "dynamic": True}
SIMPLEUI_ICON = {
    "人口查询": "fas fa-search",
    "人口管理": "fas fa-users",
    "数据变更": "fas fa-edit",
}

# ============================================================================
# 十三、日志
# ============================================================================
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "[{levelname}] {asctime} {module} {process:d} {thread:d} {message}",
            "style": "{",
        },
        "simple": {"format": "[{levelname}] {asctime} {message}", "style": "{"},
    },
    "filters": {
        "require_debug_false": {"()": "django.utils.log.RequireDebugFalse"},
        "require_debug_true": {"()": "django.utils.log.RequireDebugTrue"},
    },
    "handlers": {
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "simple",
            "filters": ["require_debug_true"],
        },
        "file_info": {
            "level": "INFO",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": BASE_DIR / "logs/info.log",
            "maxBytes": 1024 * 1024 * 100,
            "backupCount": 10,
            "formatter": "verbose",
        },
        "file_error": {
            "level": "ERROR",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": BASE_DIR / "logs/error.log",
            "maxBytes": 1024 * 1024 * 10,
            "backupCount": 10,
            "formatter": "verbose",
        },
        "mail_admins": {
            "level": "ERROR",
            "class": "django.utils.log.AdminEmailHandler",
            "filters": ["require_debug_false"],
        },
    },
    "loggers": {
        "django": {
            "handlers": ["console", "file_info"],
            "level": "INFO",
            "propagate": True,
        },
        "django.server": {
            "handlers": ["console", "file_info"],
            "level": "WARNING",
            "propagate": False,
        },
        "django.request": {
            "handlers": ["file_error", "mail_admins"],
            "level": "ERROR",
            "propagate": False,
        },
        "django.security": {
            "handlers": ["file_error", "mail_admins"],
            "level": "ERROR",
            "propagate": False,
        },
        "django.db.backends": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "main": {
            "handlers": ["console", "file_info", "file_error"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

LOGS_DIR = BASE_DIR / "logs"
if not LOGS_DIR.exists():
    LOGS_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================================
# 十四、默认主键 & 自定义设置
# ============================================================================
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

PAGINATION = {"default_page_size": 30, "max_page_size": 100}

# P1-4 修复：以下三项由 auth.py 改为读 settings，保留为唯一配置源
CAPTCHA = {"length": 4, "expire_time": 300}
LOGIN_LIMIT = {"max_attempts": 5, "lockout_time": 600}
EMAIL_LIMIT = {"send_interval": 60, "max_per_hour": 10, "code_expire": 300}
