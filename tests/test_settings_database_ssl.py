"""DB sslmode/sslrootcert — env-driven, without breaking local dev/tests.

Managed Postgres behind a pooler in session mode (typically port 6432) requires TLS:
without an explicit sslmode, libpq falls back to the default `prefer` and the
connection gets dropped by the server ("server closed the connection
unexpectedly"). Fix — sslmode/sslrootcert are only put into OPTIONS when
DB_SSLMODE/DB_SSLROOTCERT are set; otherwise the key is absent and local
docker-postgres (no SSL) keeps working.

We execute core/settings/database.py in an isolated namespace under a
patched environment — the same technique as test_settings_hardening.py."""

from __future__ import annotations

import importlib.util
import os
from unittest import mock

import core.settings.database as _live_settings

_SETTINGS_PATH = _live_settings.__file__


def _exec_settings(env: dict[str, str]):
    with mock.patch.dict(os.environ, env, clear=True):
        spec = importlib.util.spec_from_file_location("_probe_database_settings", _SETTINGS_PATH)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def test_no_sslmode_env_leaves_options_without_sslmode():
    # Local dev/tests/conftest.py (127.0.0.1, no SSL) must not break on the default.
    mod = _exec_settings({})
    options = mod.DATABASES["default"]["OPTIONS"]
    assert "sslmode" not in options
    assert "sslrootcert" not in options


def test_explicit_sslmode_and_rootcert_applied_for_managed_pg():
    mod = _exec_settings({"DB_SSLMODE": "verify-full", "DB_SSLROOTCERT": "/x"})
    options = mod.DATABASES["default"]["OPTIONS"]
    assert options["sslmode"] == "verify-full"
    assert options["sslrootcert"] == "/x"


def test_conn_max_age_default_zero_pooler_safe():
    # Connections can't be held open behind a managed pooler: keeping every
    # thread/greenlet alive eats up session-pool slots.
    mod = _exec_settings({})
    assert mod.DATABASES["default"]["CONN_MAX_AGE"] == 0


def test_conn_max_age_env_override_for_direct_connection():
    mod = _exec_settings({"DB_CONN_MAX_AGE": "60"})
    assert mod.DATABASES["default"]["CONN_MAX_AGE"] == 60
