"""Build the monthly shift grid with one column per role."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from core.models import DutyRosterEntry, Team, ZoneOutcomeType
from core.services.duty.resolve import resolve_member

_WINDOW_LENGTH_DAYS = 31


@dataclass(frozen=True)
class MatrixCell:
    display: str | None
    recognized: bool
    uid: str | None
    source: str | None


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
    )
    routing_roles = {
        role or "default"
        for source in (team.zones.all(), team.intake_paths.exclude(outcome_type=""))
        for role, action in source.order_by().values_list("duty_role", "outcome_type").distinct()
        if role or action == ZoneOutcomeType.MIRROR
    }
    return roster_roles, routing_roles


def distinct_roles(team: Team) -> list[str]:
    roster, routing = duty_role_sets(team)
    return sorted(roster | routing)


def build_month_matrix(team: Team, today: date, *, roles: list[str] | None = None) -> DutyMatrix:
    if roles is None:
        roles = distinct_roles(team)
    window_end = today + timedelta(days=_WINDOW_LENGTH_DAYS)

    entries = DutyRosterEntry.objects.filter(
        team=team, date__gte=today, date__lt=window_end
    ).select_related("member")
    by_date_role: dict[tuple[date, str], DutyRosterEntry] = {
        (entry.date, entry.role): entry for entry in entries
    }

    rows: list[MatrixRow] = []
    cur = today
    while cur < window_end:
        cells: dict[str, MatrixCell] = {}
        for role in roles:
            entry = by_date_role.get((cur, role))
            if entry is None:
                cells[role] = MatrixCell(display=None, recognized=True, uid=None, source=None)
            else:
                resolved = resolve_member(entry)
                cells[role] = MatrixCell(
                    display=resolved.display,
                    recognized=resolved.recognized,
                    uid=resolved.uid,
                    source=entry.source,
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
