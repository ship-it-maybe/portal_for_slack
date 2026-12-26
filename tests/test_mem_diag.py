"""Env-gated tracemalloc watcher (worker memory-growth diagnostics)."""

import tracemalloc

import core.services.mem_diag as mem_diag


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("WORKER_TRACEMALLOC", raising=False)
    assert mem_diag.start_tracemalloc_watcher_if_enabled() is None
    assert not tracemalloc.is_tracing()


def test_enabled_starts_daemon_thread(monkeypatch):
    monkeypatch.setenv("WORKER_TRACEMALLOC", "1")
    # Large interval — the thread shouldn't tick during the test run.
    monkeypatch.setenv("WORKER_TRACEMALLOC_INTERVAL_SEC", "3600")
    thread = mem_diag.start_tracemalloc_watcher_if_enabled()
    try:
        assert thread is not None
        assert thread.is_alive()
        assert thread.daemon is True
    finally:
        tracemalloc.stop()


def test_rss_mb_returns_int():
    # Returns >0 on Linux; -1 on other OSes. Either way an int, never raises.
    assert isinstance(mem_diag._rss_mb(), int)
