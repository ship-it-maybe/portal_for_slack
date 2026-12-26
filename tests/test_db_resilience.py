from __future__ import annotations

from unittest import mock

import pytest
from django.db import InterfaceError, OperationalError

from core.db_resilience import retriable_db, retry_on_db_blip

pytestmark = pytest.mark.django_db


def _fake_connection_close(monkeypatch, calls: dict) -> None:
    import core.db_resilience as mod

    fake = mock.Mock()
    fake.close.side_effect = lambda: calls.__setitem__("close", calls.get("close", 0) + 1)
    monkeypatch.setattr(mod, "connection", fake)


def test_context_manager_succeeds_first_try():
    calls = {"n": 0}
    for attempt in retry_on_db_blip(label="t"):
        with attempt:
            calls["n"] += 1
    assert calls["n"] == 1


def test_context_manager_retries_once_after_single_blip(monkeypatch):
    """One blip on the first attempt → success on the second, no extra retries."""
    calls = {"n": 0, "close": 0}
    _fake_connection_close(monkeypatch, calls)

    for attempt in retry_on_db_blip(attempts=3, base_delay=0, label="t"):
        with attempt:
            calls["n"] += 1
            if calls["n"] == 1:
                raise OperationalError("SSL SYSCALL error: EOF detected")

    assert calls["n"] == 2
    assert calls["close"] == 1


def test_context_manager_retries_interface_error(monkeypatch):
    calls = {"n": 0, "close": 0}
    _fake_connection_close(monkeypatch, calls)

    for attempt in retry_on_db_blip(attempts=3, base_delay=0, label="t"):
        with attempt:
            calls["n"] += 1
            if calls["n"] == 1:
                raise InterfaceError("connection already closed")

    assert calls["n"] == 2


def test_context_manager_raises_after_exhausting_attempts(monkeypatch):
    """Persistent failure (every attempt fails) — the original exception propagates after N tries."""
    calls = {"n": 0, "close": 0}
    _fake_connection_close(monkeypatch, calls)

    with pytest.raises(OperationalError, match="server closed"):
        for attempt in retry_on_db_blip(attempts=3, base_delay=0, label="t"):
            with attempt:
                calls["n"] += 1
                raise OperationalError("server closed the connection unexpectedly")

    assert calls["n"] == 3
    assert calls["close"] == 3


def test_context_manager_does_not_retry_non_db_exceptions(monkeypatch):
    """Does not retry exceptions unrelated to a connection drop (ValueError etc.)."""
    calls = {"n": 0, "close": 0}
    _fake_connection_close(monkeypatch, calls)

    with pytest.raises(ValueError, match="not a db blip"):
        for attempt in retry_on_db_blip(attempts=3, base_delay=0, label="t"):
            with attempt:
                calls["n"] += 1
                raise ValueError("not a db blip")

    assert calls["n"] == 1
    assert calls["close"] == 0


def test_context_manager_does_not_retry_integrity_error(monkeypatch):
    """IntegrityError (duplicate on a unique constraint) is not a connection
    blip — don't retry it (retrying would mask a legit claim-then-act conflict)."""
    from django.db import IntegrityError

    calls = {"n": 0, "close": 0}
    _fake_connection_close(monkeypatch, calls)

    with pytest.raises(IntegrityError):
        for attempt in retry_on_db_blip(attempts=3, base_delay=0, label="t"):
            with attempt:
                calls["n"] += 1
                raise IntegrityError("duplicate key value violates unique constraint")

    assert calls["n"] == 1


def test_decorator_retries_and_returns_value(monkeypatch):
    calls = {"n": 0, "close": 0}
    _fake_connection_close(monkeypatch, calls)

    @retriable_db(attempts=3, base_delay=0, label="fn")
    def flaky() -> int:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("SSL SYSCALL error: EOF detected")
        return 42

    assert flaky() == 42
    assert calls["n"] == 2


def test_decorator_passes_through_args_and_kwargs(monkeypatch):
    @retriable_db(attempts=2, base_delay=0, label="fn")
    def add(a: int, *, b: int) -> int:
        return a + b

    assert add(1, b=2) == 3


def test_decorator_raises_after_exhausting_attempts(monkeypatch):
    calls = {"n": 0, "close": 0}
    _fake_connection_close(monkeypatch, calls)

    @retriable_db(attempts=2, base_delay=0, label="fn")
    def always_fails() -> None:
        calls["n"] += 1
        raise OperationalError("server closed the connection unexpectedly")

    with pytest.raises(OperationalError):
        always_fails()
    assert calls["n"] == 2
