"""Effective assignments for routing and previews, using only the saved schedule."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from django.utils import timezone

from core.models import DutyCalendar, DutyCalendarShift, DutyMember, DutyRosterEntrySource, Team
from core.services.duty.roster import roster_entries_for_date, team_timezone


@dataclass(frozen=True)
class Assignment:
    members: list[DutyMember]
    source: str = ""
    calendar: DutyCalendar | None = None

    @property
    def display(self) -> str:
        return ", ".join(m.display_name or m.slack_user_id for m in self.members)


class CurrentShifts:
    """Resolve any number of branches against one instant without querying per role."""

    def __init__(self, team: Team, on: date | None = None, *, calendars: list[DutyCalendar] | None = None):
        now = timezone.now()
        today = now.astimezone(team_timezone(team)).date()
        self.entries = {entry.role: entry for entry in roster_entries_for_date(team, on or today)}
        if calendars is None:
            calendars = list(team.duty_calendars.filter(is_active=True))
        self.calendars = {c.pk: c for c in calendars if c.team_id == team.pk and c.is_active}
        self.default = next((c for c in self.calendars.values() if c.is_default), None)
        self.groups: dict[int, dict[str, DutyMember]] = {
            c.pk: {} for c in self.calendars.values() if c.shared_role
        }
        if self.groups and (on is None or on == today):
            shifts = DutyCalendarShift.objects.filter(
                calendar_id__in=self.groups.keys(), calendar__team=team, calendar__is_active=True,
                member__team=team, member__is_active=True, starts_at__lte=now, ends_at__gt=now,
            ).select_related("member", "calendar").order_by("starts_at", "member__slack_user_id")
            for shift in shifts:
                # First start wins. A second overlapping event must not ping the same person twice.
                if shift.calendar.shared_role == self.calendars[shift.calendar_id].shared_role:
                    self.groups[shift.calendar_id].setdefault(shift.member.slack_user_id, shift.member)

    def calendar_for(self, *calendar_ids: int | None) -> DutyCalendar | None:
        return next((self.calendars[k] for k in calendar_ids if k is not None and k in self.calendars), self.default)

    def get(self, role: str, *calendar_ids: int | None) -> Assignment:
        calendar = self.calendar_for(*calendar_ids)
        entry = self.entries.get(role)
        if calendar and calendar.shared_role == role and (not entry or entry.source == DutyRosterEntrySource.GCAL):
            return Assignment(list(self.groups[calendar.pk].values()), DutyRosterEntrySource.GCAL, calendar)
        return Assignment([entry.member], entry.source) if entry else Assignment([])


def shift_recipients(calendar: DutyCalendar, role: str) -> list[DutyMember]:
    return CurrentShifts(calendar.team, calendars=[calendar]).get(role, calendar.pk).members
