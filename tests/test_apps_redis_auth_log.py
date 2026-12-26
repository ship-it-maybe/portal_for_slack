"""Startup log about Redis-auth status (core/apps.py)."""

import logging

from core.apps import CoreConfig


def _call_without_pytest_guard(monkeypatch):
    """Call the detector itself, bypassing the pytest guard (the guard is
    tested separately).

    The parent `support_comms` logger is configured in LOGGING with
    `propagate: False` (see core/settings/logging.py) — otherwise caplog
    (which catches via the root handler) wouldn't see records from the
    child `support_comms.startup`.
    """
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr("core.apps.sys.argv", ["run.py"])
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    CoreConfig._log_redis_auth_status()


def test_logs_info_when_password_configured(monkeypatch, caplog):
    monkeypatch.setenv("REDIS_PASSWORD", "secret")
    with caplog.at_level(logging.INFO, logger="support_comms.startup"):
        _call_without_pytest_guard(monkeypatch)
    assert any(
        r.levelno == logging.INFO and "password configured" in r.getMessage()
        for r in caplog.records
    )


def test_logs_warning_when_password_missing(monkeypatch, caplog):
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    with caplog.at_level(logging.INFO, logger="support_comms.startup"):
        _call_without_pytest_guard(monkeypatch)
    assert any(
        r.levelno == logging.WARNING and "passwordless" in r.getMessage()
        for r in caplog.records
    )


def test_skips_logging_for_non_redis_manage_command(monkeypatch, caplog):
    """One-off commands that don't use Redis (a migrate Job, etc.) don't get
    a redis-auth log line — otherwise it looks like the job depends on Redis."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr("core.apps.sys.argv", ["manage.py", "migrate"])
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    with caplog.at_level(logging.INFO, logger="support_comms.startup"):
        CoreConfig._log_redis_auth_status()
    assert caplog.records == []


def test_skips_logging_under_pytest(monkeypatch, caplog):
    """Guard: under pytest (PYTEST_CURRENT_TEST in env) — no log line at all,
    so the same line doesn't clutter test output on every run."""
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_x (call)")
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    with caplog.at_level(logging.INFO, logger="support_comms.startup"):
        CoreConfig._log_redis_auth_status()
    assert caplog.records == []
