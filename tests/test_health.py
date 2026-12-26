"""Real health checks (DB/Redis) and bolt's HTTP health server."""

import urllib.request
from unittest import mock

import pytest
from django.db import OperationalError
from django.test import RequestFactory

from core import health

pytestmark = pytest.mark.django_db


def test_check_db_ok():
    assert health.check_db() is True


def test_check_db_retries_once_on_transient_drop(monkeypatch):
    """The managed pooler dropped the connection (SSL SYSCALL EOF): the
    first SELECT fails, the second on a fresh connection (after
    connection.close) succeeds. check_db must not report a failure over a
    single blip (otherwise the scheduler crashloops).

    check_db reuses `core.db_resilience.retry_on_db_blip`
    (`connection.close()` is called by THAT module) — the fake connection
    is patched into both `health` and `db_resilience`, so both accesses
    (cursor/close) hit the same mock.
    """
    import core.db_resilience as db_resilience

    calls = {"exec": 0, "close": 0}

    class _Cur:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def execute(self, _q):
            calls["exec"] += 1
            if calls["exec"] == 1:
                raise OperationalError("SSL SYSCALL error: EOF detected")

        def fetchone(self):
            return (1,)

    fake = mock.Mock()
    fake.cursor.side_effect = _Cur
    fake.close.side_effect = lambda: calls.__setitem__("close", calls["close"] + 1)
    monkeypatch.setattr(health, "connection", fake)
    monkeypatch.setattr(db_resilience, "connection", fake)

    assert health.check_db() is True
    assert calls == {"exec": 2, "close": 1}


def test_check_db_false_after_sustained_failure(monkeypatch):
    """Persistent failure (both attempts fail) — check_db honestly returns False."""
    fake = mock.Mock()
    fake.cursor.side_effect = OperationalError("server closed the connection unexpectedly")
    monkeypatch.setattr(health, "connection", fake)

    assert health.check_db() is False


def test_healthcheck_liveness_skips_db(monkeypatch):
    """`manage.py healthcheck --liveness` only checks the broker (Redis), NOT
    the DB — a transient managed-PG flap must not kill the scheduler's exec-liveness."""
    from django.core.management import call_command

    import core.management.commands.healthcheck as cmd

    def _boom():
        raise AssertionError("check_db не должна вызываться в liveness-режиме")

    monkeypatch.setattr(cmd, "check_db", _boom)
    monkeypatch.setattr(cmd, "check_redis", lambda: True)
    call_command("healthcheck", "--liveness")  # exit 0 — no SystemExit


def test_check_redis_ok():
    assert health.check_redis() is True


def test_readyz_view_204_when_healthy():
    resp = health.readyz_view(RequestFactory().get("/readyz"))
    assert resp.status_code == 204


def test_readyz_view_204_when_db_down(monkeypatch):
    """The admin's readyz is WITHOUT check_db() —
    a transient managed-PG/pooler blip must not pull the pod out of rotation
    (see the comment in core.health.readyz_view). Redis stays in readiness."""
    monkeypatch.setattr(health, "check_db", lambda: False)
    resp = health.readyz_view(RequestFactory().get("/readyz"))
    assert resp.status_code == 204


def test_readyz_view_503_when_redis_down(monkeypatch):
    monkeypatch.setattr(health, "check_redis", lambda: False)
    resp = health.readyz_view(RequestFactory().get("/readyz"))
    assert resp.status_code == 503


def test_healthz_view_always_204():
    resp = health.healthz_view(RequestFactory().get("/healthz"))
    assert resp.status_code == 204


def test_bolt_readiness_true_when_ws_and_redis_ok():
    assert health.bolt_readiness(ws_alive=True) is True


def test_bolt_readiness_false_when_ws_down_even_if_redis_ok():
    assert health.bolt_readiness(ws_alive=False) is False


def test_bolt_readiness_false_when_redis_down_even_if_ws_alive(monkeypatch):
    monkeypatch.setattr(health, "check_redis", lambda: False)
    assert health.bolt_readiness(ws_alive=True) is False


def test_bolt_readiness_ignores_db_down(monkeypatch):
    """QUICKSTART.md's /readyz description must match this: bolt's readiness
    (used by run.py, served on :7070) does not depend on the DB — see the
    docstring on `bolt_readiness` for why. If this test ever needs to change,
    QUICKSTART.md's readyz description needs to change with it."""
    monkeypatch.setattr(health, "check_db", lambda: False)
    assert health.bolt_readiness(ws_alive=True) is True


def _get_status(port: int, path: str) -> int:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
        return r.status


def test_health_server_reflects_callables():
    state = {"live": True, "ready": True}
    server = health.run_health_server(
        liveness=lambda: state["live"],
        readiness=lambda: state["ready"],
        port=0,
    )
    try:
        port = server.server_address[1]
        assert _get_status(port, "/healthz") == 204
        assert _get_status(port, "/readyz") == 204

        state["ready"] = False
        try:
            _get_status(port, "/readyz")
            assert False, "Expected HTTP 503."
        except urllib.error.HTTPError as exc:
            assert exc.code == 503
    finally:
        server.shutdown()
        server.server_close()
