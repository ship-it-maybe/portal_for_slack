"""Check the local roster before consulting external calendars."""

from __future__ import annotations

import logging
from datetime import date
from zoneinfo import ZoneInfo

from django.utils import timezone
from django.db.models import QuerySet

from core.db_resilience import retriable_db
from core.models import DutyRosterEntry, Team

logger = logging.getLogger("support_comms.duty.roster")


def team_timezone(team: Team) -> ZoneInfo:
    """Keep roster reads, calendar imports and displayed check times on the same clock."""
    try:
        return ZoneInfo(team.duty_tz or "UTC")
    except (KeyError, ValueError):
        return ZoneInfo("UTC")


def team_today(team: Team) -> date:
    return timezone.now().astimezone(team_timezone(team)).date()


def roster_entries_for_date(team: Team, on: date | None = None) -> QuerySet[DutyRosterEntry]:
    """Shared active-recipient filter for runtime and the today's-shift summary."""
    return DutyRosterEntry.objects.filter(
        team=team, date=on or team_today(team), member__team=team, member__is_active=True,
    ).select_related("member")


@retriable_db(label="get_roster_duty")
def get_roster_duty(team: Team, role: str = "default") -> str | None:
    entry = roster_entries_for_date(team).filter(role=role).first()
    return entry.member.slack_user_id if entry else None
