"""Resolve the on-call contact for a request."""

from __future__ import annotations

from dataclasses import dataclass

from core.models import DutyRosterEntry


@dataclass(frozen=True)
class ResolvedDutyMember:
    display: str | None
    uid: str
    recognized: bool


def resolve_member(entry: DutyRosterEntry) -> ResolvedDutyMember:
    member = entry.member
    display_name = (member.display_name or "").strip()
    if display_name and display_name != member.slack_user_id:
        return ResolvedDutyMember(display=display_name, uid=member.slack_user_id, recognized=True)
    return ResolvedDutyMember(display=None, uid=member.slack_user_id, recognized=False)
