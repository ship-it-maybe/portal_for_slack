"""Resolve team overrides, then global settings, then environment defaults."""

from __future__ import annotations

import logging
import time as time_module
from datetime import time
from typing import Any, cast

from django.conf import settings as dj_settings
from django.core.cache import cache

logger = logging.getLogger("support_comms.settings_resolver")


def _safe_cache_get(key: str) -> Any:
    try:
        return cache.get(key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("cache get failed (%s): %s — fallback to DB/env", key, exc)
        return None


def _safe_cache_set(key: str, value: Any, ttl: int | None) -> None:
    try:
        cache.set(key, value, ttl)
    except Exception as exc:  # noqa: BLE001
        logger.warning("cache set failed (%s): %s", key, exc)

TEAM_LEVEL_FIELDS = frozenset(
    {
        "trigger_prefix",
        "sla_normal_hours",
        "sla_urgent_hours",
        "work_day_start",
        "work_day_end",
        "skip_weekends",
        "auto_close_hours",
        "auto_close_clarify_hours",
        "rate_limit_per_user_per_min",
        "language",
    }
)

GLOBAL_ONLY_FIELDS = frozenset(
    {
        "retention_days",
        "gcal_timeout_sec",
        "slack_department_field_id",
    }
)

ALL_SETTINGS = TEAM_LEVEL_FIELDS | GLOBAL_ONLY_FIELDS

_ENV_NAME = {
    "trigger_prefix": "TRIGGER_PREFIX",
    "sla_normal_hours": "SLA_NORMAL_HOURS",
    "sla_urgent_hours": "SLA_URGENT_HOURS",
    "work_day_start": "WORK_DAY_START",
    "work_day_end": "WORK_DAY_END",
    "skip_weekends": "SKIP_WEEKENDS",
    "auto_close_hours": "AUTO_CLOSE_HOURS",
    "auto_close_clarify_hours": "AUTO_CLOSE_CLARIFY_HOURS",
    "retention_days": "RETENTION_DAYS",
    "rate_limit_per_user_per_min": "RATE_LIMIT_PER_USER_PER_MIN",
    "gcal_timeout_sec": "GCAL_TIMEOUT_SEC",
    "slack_department_field_id": "SLACK_DEPARTMENT_FIELD_ID",
    "language": "BOT_LANGUAGE",
}

_VERSION_KEY = "botsettings:ver"
_TTL = 60
_EMPTY = (None, "")

# L1 (in-process) cache for the namespace version, layered on top of the
# Redis cache — the version is read 2x/message (get_setting called twice per
# processing pass) but changes rarely (only via post_save/post_delete signals
# on settings/commands). TTL is short (1-2s, time.monotonic — not wall clock),
# so admin edits reach the hot path almost immediately, just not instantly.
# Each process has its own L1.
_L1_TTL_SEC = 1.5
_l1_version: int | None = None
_l1_version_at: float = 0.0


def _env_default(name: str) -> Any:
    return getattr(dj_settings, _ENV_NAME[name], None)


def _version() -> int:
    global _l1_version, _l1_version_at
    now = time_module.monotonic()
    if _l1_version is not None and (now - _l1_version_at) < _L1_TTL_SEC:
        return _l1_version

    ver = _safe_cache_get(_VERSION_KEY)
    if ver is None:
        ver = 1
        _safe_cache_set(_VERSION_KEY, ver, None)
    _l1_version = ver
    _l1_version_at = now
    return ver


def _gkey(suffix: str) -> str:
    return f"botsettings:v{_version()}:{suffix}"


def bump_version() -> None:
    """Invalidate cached settings across processes."""
    global _l1_version, _l1_version_at
    try:
        cache.incr(_VERSION_KEY)
    except ValueError:
        cache.set(_VERSION_KEY, 2, None)
    _l1_version = None
    _l1_version_at = 0.0


def _cached_global_settings() -> dict[str, Any]:
    key = _gkey("global")
    data = _safe_cache_get(key)
    if data is not None:
        return data

    from core.models import BotSettings

    row = cast("dict[str, Any]", BotSettings.objects.filter(pk=1).values().first() or {})
    _safe_cache_set(key, row, _TTL)
    return row


def get_setting(name: str, team: Any | None = None) -> Any:
    return get_setting_with_source(name, team)[0]


def get_setting_with_source(name: str, team: Any | None = None) -> tuple[Any, str]:
    """The same resolution as runtime, with a source for the settings form."""
    if name not in ALL_SETTINGS:
        raise KeyError(f"Unknown setting: {name!r}")

    if team is not None and name in TEAM_LEVEL_FIELDS:
        val = getattr(team, name, None)
        if val not in _EMPTY:
            return val, "team"

    gs = _cached_global_settings()
    if gs:
        gval = gs.get(name)
        if gval not in _EMPTY:
            return gval, "global"

    # 3) env / django.conf.settings.
    return _env_default(name), "server"


def get_trigger_prefix(team: Any | None = None) -> str:
    return str(get_setting("trigger_prefix", team) or "!")


def get_language(team: Any | None = None) -> str:
    from django.utils.translation import get_supported_language_variant

    candidates = (
        get_setting("language", team),
        _env_default("language"),
        dj_settings.LANGUAGE_CODE,
    )
    for candidate in candidates:
        if not candidate:
            continue
        try:
            return get_supported_language_variant(str(candidate))
        except LookupError:
            logger.warning("unsupported bot language %r — trying next layer", candidate)
    return "en"


def get_sla_hours(team: Any | None, urgency: str) -> int:
    name = "sla_urgent_hours" if urgency == "urgent" else "sla_normal_hours"
    return int(get_setting(name, team))


def _parse_hhmm(raw: Any) -> time:
    from core.services.hhmm import parse_hhmm

    return parse_hhmm(raw)


def get_work_window(team: Any | None = None) -> tuple[time, time, bool]:
    start = _parse_hhmm(get_setting("work_day_start", team))
    end = _parse_hhmm(get_setting("work_day_end", team))
    skip = bool(get_setting("skip_weekends", team))
    return start, end, skip


def get_rate_limit(team: Any | None = None) -> int:
    return int(get_setting("rate_limit_per_user_per_min", team))


def get_auto_close_hours(team: Any | None = None) -> int:
    return int(get_setting("auto_close_hours", team))


def get_auto_close_clarify_hours(team: Any | None = None) -> int:
    return int(get_setting("auto_close_clarify_hours", team))


def get_retention_days() -> int:
    return int(get_setting("retention_days"))


def get_gcal_timeout_sec() -> int:
    return int(get_setting("gcal_timeout_sec"))


def get_department_field_id() -> str:
    return str(get_setting("slack_department_field_id") or "")


def get_downtime_mode() -> bool:
    gs = _cached_global_settings()
    if gs:
        return bool(gs.get("downtime_mode", False))
    return False


def get_downtime_message() -> str:
    gs = _cached_global_settings()
    if gs:
        msg = gs.get("downtime_message")
        if msg:
            return str(msg)

    from core.models import BotSettings

    return str(BotSettings._meta.get_field("downtime_message").default)


def get_candidate_prefixes() -> list[str]:
    """List active prefixes before the parser knows which team the user wants."""
    key = _gkey("prefixes")
    cached = _safe_cache_get(key)
    if cached is not None:
        return cached

    prefixes: set[str] = {get_trigger_prefix(None)}

    from core.models import Team

    overrides = (
        Team.objects.filter(is_active=True)
        .exclude(trigger_prefix="")
        .values_list("trigger_prefix", flat=True)
    )
    prefixes.update(p for p in overrides if p)

    result = sorted(prefixes, key=len, reverse=True)
    _safe_cache_set(key, result, _TTL)
    return result
