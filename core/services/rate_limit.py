"""Limit invocations per user and minute within this process."""

from __future__ import annotations

import threading
import time

from core.services.settings_resolver import get_rate_limit

_WINDOW_SEC = 60


class _Bucket:
    __slots__ = ("count", "window_start")

    def __init__(self, window_start: float) -> None:
        self.count = 0
        self.window_start = window_start


class RateLimiter:
    def __init__(self, per_minute: int | None = None) -> None:
        self.per_minute = per_minute
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()
        self._last_sweep = time.monotonic()

    def _sweep(self, now: float) -> None:
        stale = [
            k for k, b in self._buckets.items() if now - b.window_start >= _WINDOW_SEC
        ]
        for k in stale:
            del self._buckets[k]
        self._last_sweep = now

    def allow(self, key: str, per_minute: int | None = None) -> bool:
        limit = per_minute if per_minute is not None else self.per_minute
        if limit is None:
            limit = get_rate_limit(None)
        now = time.monotonic()
        with self._lock:
            if now - self._last_sweep >= _WINDOW_SEC:
                self._sweep(now)
            bucket = self._buckets.get(key)
            if bucket is None or now - bucket.window_start >= _WINDOW_SEC:
                bucket = _Bucket(window_start=now)
                self._buckets[key] = bucket
            bucket.count += 1
            return bucket.count <= limit


_default: RateLimiter | None = None


def default() -> RateLimiter:
    global _default
    if _default is None:
        _default = RateLimiter()
    return _default
