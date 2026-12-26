import os

from core.settings.redis_url import with_redis_password

CELERY_BROKER_URL = with_redis_password(
    os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
)
CELERY_TIMEZONE = "UTC"
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# Allow the longest retry countdown to finish before Redis can redeliver the task.
CELERY_BROKER_TRANSPORT_OPTIONS = {
    "visibility_timeout": 3600,
    # Bound waits on a half-open Redis connection.
    "socket_timeout": 30,
    "socket_connect_timeout": 10,
    "socket_keepalive": True,
    "retry_on_timeout": True,
}
