"""Retry short database operations after a transient connection failure."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from functools import wraps
from typing import ParamSpec, TypeVar

from django.db import InterfaceError, OperationalError, connection

logger = logging.getLogger("support_comms.db_resilience")

_RETRIABLE_EXCEPTIONS: tuple[type[Exception], ...] = (OperationalError, InterfaceError)

DEFAULT_ATTEMPTS = 3
DEFAULT_BASE_DELAY = 0.05

P = ParamSpec("P")
T = TypeVar("T")


class retry_on_db_blip:
    """Retry only work whose effects are safe to repeat."""

    def __init__(
        self,
        *,
        attempts: int = DEFAULT_ATTEMPTS,
        base_delay: float = DEFAULT_BASE_DELAY,
        label: str = "",
    ) -> None:
        self.attempts = attempts
        self.base_delay = base_delay
        self.label = label
        self._attempt_no = 0
        self._done = False
        self._last_exc: Exception | None = None

    def __iter__(self) -> Iterator[retry_on_db_blip]:
        while not self._done:
            self._attempt_no += 1
            if self._attempt_no > self.attempts:
                assert self._last_exc is not None
                raise self._last_exc
            if self._attempt_no > 1:
                delay = self.base_delay * (2 ** (self._attempt_no - 2))
                logger.warning(
                    "db blip retry (%s): attempt %s/%s after %s — sleeping %.2fs",
                    self.label or "?",
                    self._attempt_no,
                    self.attempts,
                    self._last_exc,
                    delay,
                )
                time.sleep(delay)
            yield self

    def __enter__(self) -> retry_on_db_blip:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: object) -> bool:
        if exc_type is None:
            self._done = True
            return False
        if not (isinstance(exc_type, type) and issubclass(exc_type, _RETRIABLE_EXCEPTIONS)):
            return False
        assert isinstance(exc, Exception)
        self._last_exc = exc
        try:
            connection.close()
        except Exception:  # noqa: BLE001
            pass
        return True


def retriable_db(
    *,
    attempts: int = DEFAULT_ATTEMPTS,
    base_delay: float = DEFAULT_BASE_DELAY,
    label: str = "",
) -> Callable[[Callable[P, T]], Callable[P, T]]:

    def decorator(fn: Callable[P, T]) -> Callable[P, T]:
        @wraps(fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            results: list[T] = []
            for attempt in retry_on_db_blip(
                attempts=attempts, base_delay=base_delay, label=label or fn.__name__
            ):
                with attempt:
                    results.append(fn(*args, **kwargs))
            return results[0]

        return wrapper

    return decorator
