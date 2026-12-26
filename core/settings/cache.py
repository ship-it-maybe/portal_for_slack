import os

from core.settings.redis_url import with_redis_password

# Separate cache eviction and flushes from the task queue.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": with_redis_password(
            os.getenv("DJANGO_CACHE_URL", "redis://localhost:6379/1")
        ),
    }
}
