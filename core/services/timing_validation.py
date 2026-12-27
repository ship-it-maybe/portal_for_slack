"""Validate proposed effective deadline settings without the runtime cache."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import chain
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from core.services.hhmm import parse_hhmm

TIMING_FIELDS = frozenset({"sla_normal_hours", "sla_urgent_hours", "work_day_start", "work_day_end"})
_deferred = ContextVar("defer_timing_validation", default=False)


def _value(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)


def _global_settings() -> Any:
    from core.models import BotSettings

    return BotSettings.objects.filter(pk=1).values(*TIMING_FIELDS).first() or {}


@contextmanager
def defer_timing_validation() -> Iterator[None]:
    """Allow an atomic multi-row import after validating its final snapshot.

    The caller must use validate_timing_snapshot on all proposed settings and
    teams before committing. This only defers model clean/save timing checks.
    """
    token = _deferred.set(True)
    try:
        yield
    finally:
        _deferred.reset(token)


def validate_timing_configuration(team: Any = None, *, global_settings: Any = None) -> None:
    """Validate one effective configuration from models or dictionaries.

    An omitted global_settings reads the singleton directly, never its cache.
    Pass a complete proposed global row when validating an import or admin edit.
    """
    global_row = _global_settings() if global_settings is None else global_settings
    values = {}
    for name in TIMING_FIELDS:
        value = _value(team, name)
        if value in (None, ""):
            value = _value(global_row, name)
        if value in (None, ""):
            value = getattr(settings, name.upper(), None)
        values[name] = value
    errors: dict[str, list[str]] = {}
    for name in ("sla_normal_hours", "sla_urgent_hours"):
        try:
            if int(values[name]) <= 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            errors[name] = [_("The deadline must be greater than zero. Set a positive team or global value.")]
    parsed = {}
    for name in ("work_day_start", "work_day_end"):
        try:
            parsed[name] = parse_hhmm(values[name])
        except ValueError as exc:
            errors[name] = [str(exc)]
    if len(parsed) == 2 and parsed["work_day_start"] >= parsed["work_day_end"]:
        message = _("Effective work day start must be earlier than its end. Check team and global values.")
        errors["work_day_start"] = [message]
        errors["work_day_end"] = [message]
    if errors:
        raise ValidationError(errors)


def validate_timing_snapshot(global_settings: Any, teams: Iterable[Any]) -> None:
    """Validate a complete proposed global row and final teams before import.

    Errors retain global form field names and identify affected team triggers.
    """
    errors: dict[str, list[str]] = {}
    for team in chain((None,), teams):
        try:
            validate_timing_configuration(team, global_settings=global_settings)
        except ValidationError as exc:
            label = _value(team, "trigger") if team is not None else None
            for name, messages in exc.message_dict.items():
                errors.setdefault(name, []).extend(
                    [_("Team %(team)s: %(message)s") % {"team": label, "message": message}
                     if team is not None else message for message in messages]
                )
    if errors:
        raise ValidationError(errors)


def validate_timing_save(instance: Any, *, global_change: bool = False, update_fields: Any = None) -> None:
    """Validate timing writes; unrelated updates do not scan existing teams."""
    if _deferred.get() or (update_fields is not None and not TIMING_FIELDS.intersection(update_fields)):
        return
    prior = type(instance).objects.filter(pk=instance.pk).values(*TIMING_FIELDS).first() if instance.pk else None
    proposed = {name: _value(instance, name) for name in TIMING_FIELDS}
    if prior is not None and update_fields is not None:
        proposed = {name: proposed[name] if name in update_fields else prior[name] for name in TIMING_FIELDS}
    changed = prior is None or any(proposed[name] != prior[name] for name in TIMING_FIELDS)
    if not changed:
        return
    if global_change:
        from core.models import Team

        validate_timing_snapshot(proposed, Team.objects.all().values("trigger", *TIMING_FIELDS))
    else:
        validate_timing_configuration(proposed)


def validate_timing_clean(instance: Any, *, global_change: bool = False) -> None:
    if _deferred.get():
        return
    if global_change:
        validate_timing_configuration(global_settings=instance)
        validate_timing_save(instance, global_change=True)
    else:
        validate_timing_configuration(instance)
