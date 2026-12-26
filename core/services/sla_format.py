"""Format deadlines in the requester's language and the team's time zone."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy
from django.utils.translation import pgettext_lazy

from core.models import RequestUrgency
from core.services.working_hours import (
    deadline_on_calendar_weekend,
    sla_spans_weekend,
)

if TYPE_CHECKING:
    from core.models import Team

_MONTHS = (
    pgettext_lazy("SLA deadline month (genitive in Russian)", "January"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "February"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "March"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "April"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "May"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "June"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "July"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "August"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "September"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "October"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "November"),
    pgettext_lazy("SLA deadline month (genitive in Russian)", "December"),
)


def _team_tz(team: Team | None) -> ZoneInfo:
    tzname = getattr(team, "duty_tz", None) or "UTC"
    try:
        return ZoneInfo(tzname)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def format_resolution_deadline(deadline: datetime, team: Team) -> str:
    """Absolute deadline for a card that can stay visible for months."""
    local = deadline.astimezone(_team_tz(team))
    offset = local.strftime("%z")
    return f"{local.day} {_MONTHS[local.month - 1]} {local:%Y, %H:%M} (UTC{offset[:3]}:{offset[3:]})"


def format_sla_deadline(
    deadline: datetime | None, team: Team | None = None, now: datetime | None = None
) -> str:
    if deadline is None:
        return "—"
    tz = _team_tz(team)
    local = deadline.astimezone(tz)
    today = (now or timezone.now()).astimezone(tz).date()
    time_str = local.strftime("%H:%M")
    if local.date() == today:
        day_str = _("today")
    elif local.date() == today + timedelta(days=1):
        day_str = _("tomorrow")
    else:
        month_name = _MONTHS[local.month - 1]
        day_str = f"{local.day} {month_name}"
    return f"{day_str}, {time_str}"


_URGENCY_LABELS: dict[str, Any] = {
    RequestUrgency.URGENT: _lazy("urgent"),
    RequestUrgency.NORMAL: _lazy("normal"),
}


def format_urgency_label(urgency: str) -> str:
    label = _URGENCY_LABELS.get(urgency, urgency)
    return str(label)

def _should_note_weekend_response(
    urgency: str,
    deadline: datetime,
    team: Team | None = None,
    now: datetime | None = None,
) -> bool:
    if deadline_on_calendar_weekend(deadline, team=team):
        return True
    return sla_spans_weekend(now or timezone.now(), deadline, team=team)


def build_author_sla_lines(
    urgency: str,
    deadline: datetime | None,
    team: Team | None = None,
    now: datetime | None = None,
) -> list[str]:
    if deadline is None:
        return [_("We'll clarify the response deadline separately if needed.")]

    lines = [
        _("Expected response time: *%(deadline)s*")
        % {"deadline": format_sla_deadline(deadline, team=team, now=now)}
    ]
    if urgency == RequestUrgency.URGENT:
        lines.append(_("_Urgent request — the deadline is counted in working hours._"))
    else:
        lines.append(_("_Only working hours count for regular requests._"))
    if _should_note_weekend_response(urgency, deadline, team=team, now=now):
        lines.append(
            _("_The answer may come next week — the team doesn't work on weekends._")
        )
    return lines


def build_sla_breach_author_message(request_id: int) -> str:
    return _(
        ":hourglass_flowing_sand: Request #%(id)s needs a bit more time from the "
        "team — we're already aware and will answer in this thread soon."
    ) % {"id": request_id}


__all__ = [
    "build_author_sla_lines",
    "build_sla_breach_author_message",
    "format_sla_deadline",
]
