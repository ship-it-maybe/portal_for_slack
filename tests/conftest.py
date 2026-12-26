import os

import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")
os.environ.setdefault("SECRET_KEY", "test")
os.environ.setdefault("DB_HOST", "127.0.0.1")
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_NAME", "portal_test")
os.environ.setdefault("DB_USER", "portal")
os.environ.setdefault("DB_PASSWORD", "portal")
# Do NOT set ADMIN_LANGUAGE/BOT_LANGUAGE here — it silently has no effect.
# pytest-django imports core.settings during plugin configuration, which is
# where LANGUAGE_CODE/BOT_LANGUAGE get read from the environment, and that
# happens before pytest imports this file at all. The language is pinned one
# layer down instead, in core/settings/test.py, which pytest points at through
# DJANGO_SETTINGS_MODULE — that works for every way of launching the suite.

# Use dummy Slack credentials in handler tests.
os.environ.setdefault("SLACK_OAUTH_TOKEN", "xoxb-test-token")
os.environ.setdefault("SLACK_SIGNING_TOKEN", "test-signing-secret")
os.environ.setdefault("SLACK_APP_TOKEN", "xapp-test-token")
os.environ["MIRROR_DELIVER_SYNC"] = "1"


@pytest.fixture(autouse=True)
def _mirror_deliver_sync(settings):
    """Synchronous mirror delivery in tests (no Redis/Celery)."""
    settings.MIRROR_DELIVER_SYNC = True


@pytest.fixture(autouse=True)
def _reset_active_language():
    """Restore the active translation after handlers that change it."""
    from django.utils import translation

    original = translation.get_language()
    yield
    translation.activate(original)


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    """Isolate tests from the settings cache in Redis (versioned namespace).

    settings_resolver also keeps an in-process L1 version cache
    (module-level _l1_version/_l1_version_at) — reset that too, otherwise a
    version from one test "survives" (within the L1 TTL) into the next.
    """
    from django.core.cache import cache

    from core.services import settings_resolver

    def _reset_l1():
        settings_resolver._l1_version = None
        settings_resolver._l1_version_at = 0.0

    try:
        cache.clear()
    except Exception:
        pass
    _reset_l1()
    yield
    try:
        cache.clear()
    except Exception:
        pass
    _reset_l1()
