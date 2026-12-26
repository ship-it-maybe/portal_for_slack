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
from core.services.duty.resolve import resolve_member
from core.services.duty.roster import roster_entries_for_date
from core.services.duty.sync_status import SyncStatus, sync_status


def build_today_shifts(
    team: Team, *, source_statuses: dict[str, SyncStatus] | None = None,
    roles: list[str] | None = None, on: date | None = None,
) -> list[dict[str, Any]]:
    """Return role, uid/display or None, translated source and SyncStatus/None.

    Dates use the team's zone. Manual assignments include replacements; imported
    shifts show the shared receipt for that source. Inactive members never count
    as recipients. Empty roles stay visible so callers can offer an assignment.
    """
    entries = {entry.role: entry for entry in roster_entries_for_date(team, on)}
    statuses = dict(source_statuses or {})
    shifts = []
    for role in roles if roles is not None else distinct_roles(team):
        entry = entries.get(role)
        uid = entry.member.slack_user_id if entry else None
        resolved = resolve_member(entry) if entry else None
        source = entry.source if entry else ""
        if source in {"gcal", "sheet"} and source not in statuses:
            statuses[source] = sync_status(team, source)
        shifts.append({
            "role": role, "uid": uid,
            "display": (resolved.display or resolved.uid) if resolved else None,
            "source": {
                "manual": _("Manual assignment / replacement"),
                "gcal": _("Google Calendar"), "sheet": _("Google Sheets"),
            }.get(source, ""),
            "status": statuses.get(source),
        })
    return shifts
