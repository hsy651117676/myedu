# main/cache.py
"""全项目统一的 Redis 缓存入口。

业务代码::
    from main.cache import redis_cache as cache
对应 settings.CACHES["redis_cache"]。
"""

from django.core.cache import caches


class _RedisCacheProxy:
    """惰性解析 alias，避免模块导入时就要求 settings 已配置。"""

    @property
    def _cache(self):
        return caches["redis_cache"]

    def __getattr__(self, name):
        return getattr(self._cache, name)


redis_cache = _RedisCacheProxy()
