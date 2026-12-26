import logging
import os
import sys

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _

logger = logging.getLogger("support_comms.startup")

_NON_REDIS_MANAGE_COMMANDS = frozenset(
    {
        "migrate",
        "makemigrations",
        "showmigrations",
        "sqlmigrate",
        "collectstatic",
        "createsuperuser",
        "ensure_superuser",
        "check",
        "dumpdata",
        "loaddata",
        "shell",
    }
)


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = _("Portal")
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from core import signals  # noqa: F401

        self._log_redis_auth_status()

    @staticmethod
    def _log_redis_auth_status() -> None:
        if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.argv[0]:
            return
        argv = sys.argv
        if (
            os.path.basename(argv[0]).startswith("manage")
            and len(argv) > 1
            and argv[1] in _NON_REDIS_MANAGE_COMMANDS
        ):
            return
        from core.settings.redis_url import redis_auth_configured

        if redis_auth_configured():
            logger.info("Redis auth: password configured")
        else:
            logger.warning(
                "Redis auth: passwordless (only OK if requirepass is disabled on the Redis side)"
            )
