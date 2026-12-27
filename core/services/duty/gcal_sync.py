"""Import shifts from the team's active calendars."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as translate
from google.auth.exceptions import GoogleAuthError
from core.slack_client import slack_client

from core.models import (
    DutyCalendar,
    DutyMember,
    DutyRosterEntry,
    DutyRosterEntrySource,
    Team,
)
from core.services.duty.google_calendar import (
    _EMAIL_REGEX,
    _GCAL_NETWORK_ERRORS,
    _SLACK_ID_REGEX,
    _SLACK_MENTION_REGEX,
    _extract_id_from_description,
    _first_non_empty_line,
    GoogleCalendarDutyProvider,
    email_to_slack_user,
)
from core.services.idempotency import conditional_update
from core.services.duty.roster import team_timezone
from core.services.duty.roster_import import _normalize_role, _role_key
from core.services.duty.sync_status import access_denied, record_sync

logger = logging.getLogger("support_comms.duty.gcal_sync")

DEFAULT_DAYS_AHEAD = 14


@dataclass
class RosterSyncReport:
    created: int = 0
    updated: int = 0
    deleted: int = 0
    members_created: int = 0
    errors: list[str] = field(default_factory=list)
    changes: list[dict[str, str]] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    outcome: str = "success"
    matched: int | None = None
    denied: bool = False

    def add_issue(self, message: str) -> None:
        self.errors.append(message)
        self.issues.append(message)


def _role_slug(summary: str | None) -> str:
    return _normalize_role(summary)


def _event_day_range(event: dict, tz: ZoneInfo) -> list[date]:
    """Expand multi-day events into the local dates they cover."""
    start = event.get("start") or {}
    end = event.get("end") or {}

    if start.get("date"):
        start_d = date.fromisoformat(start["date"])
        end_d = date.fromisoformat(end.get("date") or start["date"])
        if end_d <= start_d:
            end_d = start_d + timedelta(days=1)
        days = []
        d = start_d
        while d < end_d:
            days.append(d)
            d += timedelta(days=1)
        return days

    start_raw = start.get("dateTime")
    end_raw = end.get("dateTime")
    if not start_raw or not end_raw:
        return []
    start_dt = datetime.fromisoformat(start_raw.replace("Z", "+00:00")).astimezone(tz)
    end_dt = datetime.fromisoformat(end_raw.replace("Z", "+00:00")).astimezone(tz)

    start_d = start_dt.date()
    end_d = end_dt.date()
    if end_d > start_d and end_dt.time() == time.min:
        end_d -= timedelta(days=1)
    if end_d < start_d:
        end_d = start_d
    days = []
    d = start_d
    while d <= end_d:
        days.append(d)
        d += timedelta(days=1)
    return days


def _guess_display_name(description: str | None) -> str:
    head = _first_non_empty_line(description or "")
    if not head:
        return ""
    if (
        _SLACK_MENTION_REGEX.fullmatch(head)
        or _SLACK_ID_REGEX.fullmatch(head)
        or _EMAIL_REGEX.fullmatch(head)
    ):
        return ""
    return head


def _resolve_or_create_member(
    team: Team, slack_uid: str | None, email: str | None, event: dict, report: RosterSyncReport
) -> DutyMember | None:
    if not slack_uid and email:
        slack_uid = email_to_slack_user(slack_client, email)

    if not slack_uid:
        return None

    display_name = (
        _guess_display_name(event.get("description"))
        or (event.get("summary") or "").strip()
        or slack_uid
    )
    # A concurrent import may already have created this member.
    member, created = DutyMember.objects.get_or_create(
        team=team,
        slack_user_id=slack_uid,
        defaults={"display_name": display_name[:150], "is_active": True},
    )
    if created:
        report.members_created += 1
        from core.services.log_redact import pseudonymize

        logger.info(
            "gcal_sync: auto-created DutyMember team=%s slack_uid=%s display_name=%s",
            team.trigger, pseudonymize(slack_uid), pseudonymize(display_name),
        )
    return member


def _fetch_events(service: Any, calendar_id: str, time_min: str, time_max: str) -> list[dict]:
    events: list[dict] = []
    page_token = None
    while True:
        resp = (
            service.events()
            .list(
                calendarId=calendar_id,
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=True,
                orderBy="startTime",
                maxResults=2500,
                pageToken=page_token,
            )
            .execute(num_retries=1)
        )
        events.extend(resp.get("items", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return events


def _upsert_gcal_entry(
    team: Team, day: date, role: str, member: DutyMember, report: RosterSyncReport
) -> None:
    """Resolve competing writes to the same shift."""
    existing = DutyRosterEntry.objects.filter(team=team, date=day, role=role).first()
    if existing is None:
        entry = DutyRosterEntry(
            team=team, date=day, role=role, member=member,
            source=DutyRosterEntrySource.GCAL,
        )
        try:
            with transaction.atomic():
                entry.full_clean()
                entry.save()
        except (IntegrityError, ValidationError):
            existing = DutyRosterEntry.objects.filter(team=team, date=day, role=role).first()
            if existing is None:
                report.errors.append(
                    f"{team.trigger}: concurrent write race for {day} {role} "
                    "— will retry on next sync"
                )
                return
        else:
            report.created += 1
            return

    if existing.source != DutyRosterEntrySource.GCAL:
        # Calendar sync never replaces manual or spreadsheet assignments.
        return
    if existing.member_id == member.id:
        return

    claimed = conditional_update(
        DutyRosterEntry.objects.filter(pk=existing.pk, source=DutyRosterEntrySource.GCAL),
        member=member,
    )
    if claimed == 1:
        report.updated += 1


@record_sync("gcal")
def sync_team_roster(
    team: Team, days_ahead: int = DEFAULT_DAYS_AHEAD, *, allow_empty: bool = False,
) -> RosterSyncReport:
    """Populate the team roster from active calendars."""
    report = RosterSyncReport(outcome="not_configured")
    calendars = list(DutyCalendar.objects.filter(team=team, is_active=True))
    if not calendars:
        return report

    tz = team_timezone(team)
    today = timezone.now().astimezone(tz).date()
    window_end = today + timedelta(days=days_ahead)

    provider = GoogleCalendarDutyProvider(slack_client)
    report.outcome = "failed"
    try:
        service = provider.build_service()
    except GoogleAuthError as exc:
        logger.error("gcal_sync: Google auth failed for team=%s: %s", team.trigger, exc)
        report.errors.append(f"Google auth error: {exc}")
        return report

    if service is None:
        report.outcome = "credentials_missing"
        logger.info("gcal_sync: GOOGLE_* env not configured — skipping sync for team=%s", team.trigger)
        return report

    time_min = datetime.combine(today - timedelta(days=1), time.min, tzinfo=tz).isoformat()
    time_max = datetime.combine(window_end + timedelta(days=1), time.min, tzinfo=tz).isoformat()

    desired: dict[tuple[date, str], DutyMember] = {}
    role_names: dict[str, tuple[str, str]] = {}

    for cal in calendars:
        try:
            events = _fetch_events(service, cal.calendar_id, time_min, time_max)
            report.outcome = "partial"
        except _GCAL_NETWORK_ERRORS as exc:
            report.denied |= access_denied(exc)
            logger.warning(
                "gcal_sync: fetch failed team=%s calendar=%s: %s", team.trigger, cal.calendar_id, exc
            )
            report.errors.append(f"{cal.name}: fetch failed ({exc})")
            continue
        except GoogleAuthError as exc:
            logger.error(
                "gcal_sync: Google auth failed team=%s calendar=%s: %s", team.trigger, cal.calendar_id, exc
            )
            report.errors.append(f"{cal.name}: auth error ({exc})")
            continue

        for event_no, ev in enumerate(events, start=1):
            if ev.get("status") == "cancelled":
                continue
            summary = ev.get("summary", "")
            # Count the covered dates even when the contact cannot be resolved.
            try:
                event_days = _event_day_range(ev, tz)
            except (ValueError, TypeError, OverflowError):
                event_days = []
            if not event_days:
                report.add_issue(translate("Check the start and end dates of this event."))
                continue
            valid_days = [day for day in event_days if today <= day < window_end]
            if not valid_days:
                continue

            try:
                role = _role_key(summary, role_names, translate("%(calendar)s, event %(number)s") % {
                    "calendar": cal.name, "number": event_no,
                })
            except ValueError as exc:
                report.add_issue(f"{cal.name}: {exc}")
                continue

            slack_uid, email = _extract_id_from_description(ev.get("description"))
            member = _resolve_or_create_member(team, slack_uid, email, ev, report)
            if member is None:
                report.add_issue(
                    translate("Check the Slack ID or email in event %(number)s of %(calendar)s.")
                    % {"calendar": cal.name, "number": event_no}
                )
                continue

            if not member.is_active:
                report.add_issue(f"{cal.name}: " + translate("This duty officer is inactive."))
                continue
            for day in valid_days:
                if (day, role) in desired:
                    report.add_issue(
                        f"{cal.name}: " + translate("duplicate date and role (%(day)s %(role)s)")
                        % {"day": day, "role": role}
                    )
                    continue
                desired[(day, role)] = member

    report.matched = len(desired)
    if not report.errors and not desired and not allow_empty and DutyRosterEntry.objects.filter(
        team=team, source=DutyRosterEntrySource.GCAL, date__gte=today, date__lt=window_end,
    ).exists():
        report.add_issue(translate(
            "No shifts found. To remove shifts from this source, confirm an empty schedule."
        ))
    if report.errors:
        return report
    with transaction.atomic():
        seen_keys: set[tuple[date, str]] = set()
        for (day, role), member in desired.items():
            seen_keys.add((day, role))
            _upsert_gcal_entry(team, day, role, member, report)

        if report.errors:
            return report

        stale = DutyRosterEntry.objects.filter(
            team=team,
            source=DutyRosterEntrySource.GCAL,
            date__gte=today,
            date__lt=window_end,
        )
        for entry in stale:
            if (entry.date, entry.role) not in seen_keys:
                deleted_count, _ = DutyRosterEntry.objects.filter(
                    pk=entry.pk, source=DutyRosterEntrySource.GCAL
                ).delete()
                report.deleted += deleted_count

    report.outcome = "success"
    return report


def sync_all_teams(days_ahead: int = DEFAULT_DAYS_AHEAD) -> dict[str, RosterSyncReport]:
    reports: dict[str, RosterSyncReport] = {}
    for team in Team.objects.all():
        try:
            reports[team.trigger] = sync_team_roster(team, days_ahead=days_ahead)
        except Exception as exc:  # noqa: BLE001
            logger.warning("gcal_sync: unexpected error syncing team=%s: %s", team.trigger, exc)
            reports[team.trigger] = RosterSyncReport(outcome="failed", errors=["Unexpected synchronization failure"])
    return reports
