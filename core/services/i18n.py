"""Select a language per interaction without leaking it to the next one."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import Any

from django.utils import translation

from core.services.settings_resolver import get_language


@contextmanager
def bot_language(team: Any | None = None) -> Iterator[str]:
    """Restore the previous language when the block exits."""
    lang = get_language(team)
    with translation.override(lang):
        yield lang


def localized(handler: Callable[..., Any]) -> Callable[..., Any]:

    @wraps(handler)
    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        with bot_language():
            return handler(*args, **kwargs)

    _wrapped._bot_localized = True  # type: ignore[attr-defined]
    return _wrapped


def activate_team_language(team: Any) -> str:
    """Select the team language for the current execution context."""
    lang = get_language(team)
    translation.activate(lang)
    return lang
