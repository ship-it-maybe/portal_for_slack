"""Invalidate cached settings after changes through the ORM."""

from __future__ import annotations

from typing import Any

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from core.models import BotSettings, Team
from core.services.settings_resolver import bump_version


@receiver(post_save, sender=BotSettings)
@receiver(post_delete, sender=BotSettings)
def _invalidate_on_botsettings_change(**kwargs: Any) -> None:
    bump_version()


@receiver(post_save, sender=Team)
@receiver(post_delete, sender=Team)
def _invalidate_on_team_change(**kwargs: Any) -> None:
    bump_version()
