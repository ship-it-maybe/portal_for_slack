"""Display-only roster differences for authorized team views. No provider payloads."""
from __future__ import annotations

from datetime import datetime, time

from core.models import DutyCalendarShift, DutyRosterEntry, Team
from core.services.duty.roster import team_timezone, team_today

# Several people can have the exact same interval. Calendar and person keep
# their rows distinct without exposing either as part of the role label.
Snapshot = dict[tuple[str, str, int, str], tuple[str, str, str]]


def roster_snapshot(team: Team, *, intervals: bool = False) -> Snapshot:
    result: Snapshot = {
        (entry.date.isoformat(), entry.role, 0, ""): (
            entry.member.display_name or entry.member.slack_user_id, entry.source, entry.member.slack_user_id,
        )
        for entry in DutyRosterEntry.objects.filter(team=team, member__team=team).select_related("member")
    }
    if intervals:
        tz = team_timezone(team)
        shifts = DutyCalendarShift.objects.filter(
            calendar__team=team, member__team=team, ends_at__gt=datetime.combine(team_today(team), time.min, tz),
        ).select_related("calendar", "member")
        for shift in shifts:
            start, end = shift.starts_at.astimezone(tz), shift.ends_at.astimezone(tz)
            period = f"{start:%Y-%m-%d %H:%M} – {end:%Y-%m-%d %H:%M}"
            label = f"{shift.calendar.shared_role} · {shift.calendar.name}"
            uid = shift.member.slack_user_id
            result[period, label, shift.calendar_id, uid] = shift.member.display_name or uid, "gcal", uid
    return result


def roster_changes(before: Snapshot, after: Snapshot) -> list[dict[str, str]]:
    changes = []
    for key in sorted(before.keys() | after.keys()):
        if before.get(key) == after.get(key):
            continue
        old, old_source, old_member = before.get(key, ("", "", ""))
        new, new_source, new_member = after.get(key, ("", "", ""))
        changes.append({
            "date": key[0], "role": key[1], "before": old, "after": new,
            "before_source": old_source, "after_source": new_source,
            "before_member": old_member, "after_member": new_member,
        })
    return changes
