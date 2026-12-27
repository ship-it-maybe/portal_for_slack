"""Display-only roster differences for authorized team views; no provider payloads."""
from __future__ import annotations

from core.models import DutyRosterEntry, Team


def roster_snapshot(team: Team) -> dict[tuple[str, str], tuple[str, str, str]]:
    return {
        (entry.date.isoformat(), entry.role): (
            entry.member.display_name or entry.member.slack_user_id, entry.source, entry.member.slack_user_id,
        )
        for entry in DutyRosterEntry.objects.filter(team=team).select_related("member")
    }


def roster_changes(
    before: dict[tuple[str, str], tuple[str, str, str]], after: dict[tuple[str, str], tuple[str, str, str]],
) -> list[dict[str, str]]:
    return [
        {"date": day, "role": role, "before": before.get((day, role), ("", "", ""))[0],
         "after": after.get((day, role), ("", "", ""))[0],
         "before_source": before.get((day, role), ("", "", ""))[1],
         "after_source": after.get((day, role), ("", "", ""))[1],
         "before_member": before.get((day, role), ("", "", ""))[2],
         "after_member": after.get((day, role), ("", "", ""))[2]}
        for day, role in sorted(before.keys() | after.keys())
        if before.get((day, role)) != after.get((day, role))
    ]
