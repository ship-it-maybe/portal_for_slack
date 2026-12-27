"""Keep the settings cache in step with committed changes."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_delete, post_migrate, post_save
from django.dispatch import receiver

from core.models import BotSettings, Team
from core.services.settings_resolver import bump_version

# None means a regular admin or ORM edit. A transfer starts clean and marks
# itself dirty on the first settings write, even if it touches many teams.
_pending: ContextVar[bool | None] = ContextVar("pending_config_change", default=None)


def importing_configuration() -> bool:
    return _pending.get() is not None


@contextmanager
def batch_settings_changes() -> Iterator[None]:
    token = _pending.set(False)
    try:
        yield
        if _pending.get():
            transaction.on_commit(bump_version)
    finally:
        _pending.reset(token)


@receiver(post_save, sender=Team)
@receiver(post_delete, sender=Team)
@receiver(post_save, sender=BotSettings)
@receiver(post_delete, sender=BotSettings)
def _settings_changed(**kwargs: Any) -> None:
    if importing_configuration():
        _pending.set(True)
    else:
        bump_version()


@receiver(post_migrate)
def seed_clarification_timer(sender: Any, *, apps: Any = None, using: str = "default",
                             plan: Any = None, **kwargs: Any) -> None:
    """The initial settings migration predates the clarification timer."""
    if sender.label != "core" or not plan:
        return
    installed = {step.name for step, reverse in plan if not reverse and step.app_label == "core"}
    if {"0005_seed_botsettings", "0017_auto_close_clarify_and_last_clarify_at"} <= installed:
        model = apps.get_model("core", "BotSettings")
        model.objects.using(using).filter(pk=1).update(auto_close_clarify_hours=settings.AUTO_CLOSE_CLARIFY_HOURS)
