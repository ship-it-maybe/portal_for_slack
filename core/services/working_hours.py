"""Compute resolution deadlines on a team's local work calendar."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone

from core.services.settings_resolver import get_sla_hours, get_work_window

if TYPE_CHECKING:
    from core.models import Team

logger = logging.getLogger("support_comms.working_hours")

_MAX_ITER_DAYS = 100_000


def _resolve_tz(team: Team | None) -> ZoneInfo:
    tzname = getattr(team, "duty_tz", None) or "UTC"
    try:
        return ZoneInfo(tzname)
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning(
            "invalid duty_tz=%r for team=%s — misconfiguration, falling back to UTC",
            tzname, getattr(team, "trigger", "?"),
        )
        return ZoneInfo("UTC")


def add_working_hours(start: datetime, hours: float, team: Team | None = None) -> datetime:
    """Advance through working hours in the team's time zone."""
    if hours <= 0:
        raise ValueError(
            f"The deadline must be greater than zero (got {hours} hours). Check sla_normal_hours "
            "and sla_urgent_hours for the team or in general bot settings."
        )

    tz = _resolve_tz(team)
    if start.tzinfo is None:
        start = timezone.make_aware(start, timezone=tz)

    work_start, work_end, skip_weekends = get_work_window(team)

    if work_start >= work_end:
        raise ValueError(
            f"The work day must start before it ends ({work_start.isoformat()} "
            f">= {work_end.isoformat()}). Check WORK_DAY_START and WORK_DAY_END "
            "for the team or in general bot settings."
        )

    def _is_working_day(d: date) -> bool:
        if skip_weekends and d.weekday() >= 5:
            return False
        return True

    cur = start.astimezone(tz)
    remaining = timedelta(hours=hours)

    guard = 0
    while remaining > timedelta(0):
        guard += 1
        if guard > _MAX_ITER_DAYS:
            raise RuntimeError(
                "Could not calculate a deadline within the iteration limit. "
                "Check the work schedule."
            )

        if not _is_working_day(cur.date()):
            cur = datetime.combine(
                cur.date() + timedelta(days=1), work_start, tzinfo=tz
            )
            continue

        day_start = datetime.combine(cur.date(), work_start, tzinfo=tz)
        day_end = datetime.combine(cur.date(), work_end, tzinfo=tz)

        if cur < day_start:
            cur = day_start
        if cur >= day_end:
            cur = datetime.combine(
                cur.date() + timedelta(days=1), work_start, tzinfo=tz
            )
            continue

        window = day_end - cur
        if remaining <= window:
            cur = cur + remaining
            remaining = timedelta(0)
        else:
            remaining -= window
            cur = datetime.combine(
                cur.date() + timedelta(days=1), work_start, tzinfo=tz
            )

    return cur.astimezone(UTC)


def compute_sla_deadline(
    urgency: str, team: Team | None = None, now: datetime | None = None
) -> datetime:
    now = now or timezone.now()
    hours = get_sla_hours(team, urgency)
    return add_working_hours(now, hours, team=team)


def is_working_time(moment: datetime, team: Team | None = None) -> bool:
    tz = _resolve_tz(team)
    if moment.tzinfo is None:
        moment = timezone.make_aware(moment, timezone=tz)

    work_start, work_end, skip_weekends = get_work_window(team)
    local = moment.astimezone(tz)

    if skip_weekends and local.weekday() >= 5:
        return False

    t = local.time()
    return work_start <= t < work_end


def is_sla_breach_effective(
    urgency: str, team: Team | None = None, now: datetime | None = None
) -> bool:
    """Decide whether to report an overdue request at the current local time."""
    return is_working_time(now or timezone.now(), team=team)


def deadline_on_calendar_weekend(deadline: datetime, team: Team | None = None) -> bool:
    tz = _resolve_tz(team)
    return deadline.astimezone(tz).weekday() >= 5


def sla_spans_weekend(
    start: datetime, deadline: datetime, team: Team | None = None
) -> bool:
    _, _, skip_weekends = get_work_window(team)
    if not skip_weekends:
        return False

    tz = _resolve_tz(team)
    cur = start.astimezone(tz).date()
    end = deadline.astimezone(tz).date()
    if cur > end:
        return False

    while cur <= end:
        if cur.weekday() >= 5:
            return True
        cur += timedelta(days=1)
    return False


__all__ = [
    "add_working_hours",
    "compute_sla_deadline",
    "deadline_on_calendar_weekend",
    "is_sla_breach_effective",
    "is_working_time",
    "sla_spans_weekend",
]
