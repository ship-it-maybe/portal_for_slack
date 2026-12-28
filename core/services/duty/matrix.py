"""Build the monthly shift grid with one column per role."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from core.models import DutyCalendarShift, DutyRosterEntry, Team, ZoneOutcomeType
from core.services.duty.roster import team_timezone
from core.services.duty.resolve import resolve_member

_WINDOW_LENGTH_DAYS = 31


@dataclass(frozen=True)
class MatrixCell:
    display: str | None
    recognized: bool
    uid: str | None
    source: str | None
    intervals: list[str] = field(default_factory=list)
    member_id: int | None = None


@dataclass(frozen=True)
class MatrixRow:
    date: date
    is_today: bool
    is_weekend: bool
    cells: dict[str, MatrixCell] = field(default_factory=dict)


@dataclass(frozen=True)
class DutyMatrix:
    roles: list[str]
    rows: list[MatrixRow]


def duty_role_sets(team: Team) -> tuple[set[str], set[str]]:
    """Include the default role for routes with no explicit role."""
    roster_roles = set(
        DutyRosterEntry.objects.filter(team=team)
        .order_by()
        .values_list("role", flat=True)
        .distinct()
        .union(team.duty_calendars.filter(is_active=True).exclude(shared_role="")
               .order_by().values_list("shared_role", flat=True))
    )
    routes = team.zones.order_by().values_list("duty_role", "outcome_type").union(
        team.intake_paths.exclude(outcome_type="").order_by().values_list("duty_role", "outcome_type")
    )
    routing_roles = {
        role or "default"
        for role, action in routes
        if role or action == ZoneOutcomeType.MIRROR
    }
    return roster_roles, routing_roles


def distinct_roles(team: Team) -> list[str]:
    roster, routing = duty_role_sets(team)
    return sorted(roster | routing)


def _calendar_cells(team: Team, start: date, end: date) -> dict[tuple[date, str], list[str]]:
    tz = team_timezone(team)
    shifts = DutyCalendarShift.objects.filter(
        calendar__team=team, calendar__is_active=True, member__is_active=True, member__team=team,
        starts_at__lt=datetime.combine(end, time.min, tz), ends_at__gt=datetime.combine(start, time.min, tz),
    ).exclude(calendar__shared_role="").select_related("calendar", "member").order_by(
        "starts_at", "member__slack_user_id"
    )
    result: dict[tuple[date, str], list[str]] = {}
    for shift in shifts:
        first, last = shift.starts_at.astimezone(tz), shift.ends_at.astimezone(tz)
        day = max(first.date(), start)
        while day < end and day <= last.date():
            if day == last.date() and last.time() == time.min:
                break
            begin = first.strftime("%H:%M") if day == first.date() else "00:00"
            finish = last.strftime("%H:%M") if day == last.date() else "24:00"
            name = shift.member.display_name or shift.member.slack_user_id
            result.setdefault((day, shift.calendar.shared_role), []).append(
                f"{begin}–{finish} · {name} · {shift.calendar.name}"
            )
            day += timedelta(days=1)
    return result


def build_month_matrix(team: Team, today: date, *, roles: list[str] | None = None) -> DutyMatrix:
    if roles is None:
        roles = distinct_roles(team)
    window_end = today + timedelta(days=_WINDOW_LENGTH_DAYS)

    entries = DutyRosterEntry.objects.filter(
        team=team, member__team=team, date__gte=today, date__lt=window_end
    ).select_related("member")
    by_date_role: dict[tuple[date, str], DutyRosterEntry] = {
        (entry.date, entry.role): entry for entry in entries
    }

    intervals = _calendar_cells(team, today, window_end)
    rows: list[MatrixRow] = []
    cur = today
    while cur < window_end:
        cells: dict[str, MatrixCell] = {}
        for role in roles:
            entry = by_date_role.get((cur, role))
            if entry is None:
                cells[role] = MatrixCell(
                    display=None, recognized=True, uid=None, source=None, intervals=intervals.get((cur, role), []),
                )
            else:
                resolved = resolve_member(entry)
                cells[role] = MatrixCell(
                    display=resolved.display,
                    recognized=resolved.recognized,
                    uid=resolved.uid,
                    source=entry.source,
                    member_id=entry.member_id,
                )
        rows.append(
            MatrixRow(
                date=cur,
                is_today=cur == today,
                is_weekend=cur.weekday() >= 5,
                cells=cells,
            )
        )
        cur += timedelta(days=1)

    return DutyMatrix(roles=roles, rows=rows)
