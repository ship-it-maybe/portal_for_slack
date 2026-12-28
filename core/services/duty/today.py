"""Today's effective roster, shared by the home page and duty management.

Uses the same active-member lookup as request routing. Never queries Google;
an unresolved fallback stays unresolved until the authorized runtime read.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from django.utils.translation import gettext as _

from core.models import Team
from core.services.duty.matrix import distinct_roles
from core.services.duty.shifts import CurrentShifts
from core.services.duty.sync_status import SyncStatus, sync_status


def build_today_shifts(
    team: Team, *, source_statuses: dict[str, SyncStatus] | None = None,
    roles: list[str] | None = None, on: date | None = None, current: CurrentShifts | None = None,
) -> list[dict[str, Any]]:
    """Return role, uid/display or None, translated source and SyncStatus/None.

    Dates use the team's zone. Manual assignments include replacements; imported
    shifts show the shared receipt for that source. Inactive members never count
    as recipients. Empty roles stay visible so callers can offer an assignment.
    """
    current = current or CurrentShifts(team, on)
    statuses = dict(source_statuses or {})
    shifts: list[dict[str, Any]] = []

    def add_shift(role: str, calendar_id: int | None = None) -> None:
        assignment = current.get(role, calendar_id)
        uid = assignment.members[0].slack_user_id if assignment.members else None
        source = assignment.source
        if source in {"gcal", "sheet"} and source not in statuses:
            statuses[source] = sync_status(team, source)
        shifts.append({
            "role": role, "uid": uid,
            "display": assignment.display or None, "calendar": assignment.calendar,
            "multiple": len(assignment.members) > 1,
            "override": assignment.members[0].pk if source == "manual" else None,
            "shared": any(c.shared_role == role for c in current.calendars.values()),
            "source": {
                "manual": _("Manual assignment / replacement"),
                "gcal": _("Google Calendar"), "sheet": _("Google Sheets"),
            }.get(source, ""),
            "status": statuses.get(source),
        })

    for role in roles if roles is not None else distinct_roles(team):
        calendars = [c for c in current.calendars.values() if c.shared_role == role]
        if not calendars or (role in current.entries and current.entries[role].source != "gcal"):
            add_shift(role)
        else:
            for calendar in calendars:
                add_shift(role, calendar.pk)
    return shifts
