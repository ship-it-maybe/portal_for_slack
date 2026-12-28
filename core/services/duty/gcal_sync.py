"""Refresh the team's active calendars together in its local time zone.

A role line in the description takes priority over the event title. An
incomplete read preserves all assignments in the sync window.
"""
from __future__ import annotations

import logging
from functools import partial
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
    DutyCalendarShift,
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
    _event_assignment,
    _event_interval,
    _extract_id_from_description,
    _first_non_empty_line,
    GoogleCalendarDutyProvider,
    email_to_slack_user,
)
from core.services.idempotency import conditional_update
from core.services.duty.roster import team_timezone
from core.services.duty.roster_import import _normalize_role
from core.services.duty.sync_status import PreparedSync, RosterSyncReport, access_denied, run_sync

logger = logging.getLogger("support_comms.duty.gcal_sync")

DEFAULT_DAYS_AHEAD = 14
ShiftKey = tuple[datetime, datetime, str]


def _role_slug(summary: str | None) -> str:
    return _normalize_role(summary)


def _event_day_range(event: dict, tz: ZoneInfo) -> list[date]:
    """Dates touched by the half-open interval, in the team's time zone."""
    try:
        first, last = _event_interval(event, tz)
    except (ValueError, TypeError, OverflowError):
        return []
    start = first.astimezone(tz).date()
    end = (last - timedelta(microseconds=1)).astimezone(tz).date()
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def _guess_display_name(description: str | None) -> str:
    """Keep the first line as a name only if it is separate from the contact."""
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
    team: Team, slack_uid: str, display_name: str, report: RosterSyncReport,
) -> DutyMember:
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
    """Re-read a concurrent insert after the savepoint rolls back.

    The conditional update preserves a manual replacement made after our read.
    """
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
        return
    if existing.member_id == member.id:
        return

    claimed = conditional_update(
        DutyRosterEntry.objects.filter(pk=existing.pk, source=DutyRosterEntrySource.GCAL),
        member=member,
    )
    if claimed == 1:
        report.updated += 1


def sync_team_roster(
    team: Team, days_ahead: int = DEFAULT_DAYS_AHEAD, *, allow_empty: bool = False, check_only: bool = False,
) -> RosterSyncReport:
    """Read all active calendars before changing the team's schedule."""
    return run_sync(team, "gcal", check_only, partial(_read_calendars, team, days_ahead, allow_empty))


def _read_calendars(team: Team, days_ahead: int, allow_empty: bool) -> PreparedSync:
    report = RosterSyncReport(outcome="not_configured")
    calendars = list(DutyCalendar.objects.filter(team=team, is_active=True))
    if not calendars:
        return report, None

    tz = team_timezone(team)
    today = timezone.now().astimezone(tz).date()
    window_end = today + timedelta(days=days_ahead)

    provider = GoogleCalendarDutyProvider(slack_client)
    report.outcome = "failed"
    try:
        service = provider.build_service()
    except GoogleAuthError as exc:
        logger.error("gcal_sync: Google auth failed for team=%s error=%s", team.trigger, type(exc).__name__)
        report.errors.append(f"Google auth error: {type(exc).__name__}")
        return report, None

    if service is None:
        report.outcome = "credentials_missing"
        logger.info("gcal_sync: GOOGLE_* env not configured — skipping sync for team=%s", team.trigger)
        return report, None

    # Include both edges across time zones, then clip the result to local dates.
    time_min = datetime.combine(today - timedelta(days=1), time.min, tzinfo=tz).isoformat()
    time_max = datetime.combine(window_end + timedelta(days=1), time.min, tzinfo=tz).isoformat()

    intervals: dict[DutyCalendar, set[ShiftKey]] = {}
    slots: dict[tuple[date, str], tuple[str, str, str]] = {}
    role_names: dict[str, tuple[str, str]] = {}

    for cal in calendars:
        try:
            events = _fetch_events(service, cal.calendar_id, time_min, time_max)
            report.outcome = "partial"
        except _GCAL_NETWORK_ERRORS as exc:
            report.denied |= access_denied(exc)
            logger.warning(
                "gcal_sync: fetch failed team=%s source_id=%s error=%s", team.trigger, cal.pk, type(exc).__name__
            )
            report.errors.append(f"{cal.name}: fetch failed ({type(exc).__name__})")
            continue
        except GoogleAuthError as exc:
            logger.error(
                "gcal_sync: Google auth failed team=%s source_id=%s error=%s", team.trigger, cal.pk, type(exc).__name__
            )
            report.errors.append(f"{cal.name}: auth error ({type(exc).__name__})")
            continue

        if cal.shared_role:
            intervals[cal] = set()
        invalid_roles: dict[str, list[date]] = {}
        for event_no, ev in enumerate(events, start=1):
            if ev.get("status") == "cancelled":
                continue
            # Count the covered dates even when the contact cannot be resolved.
            event_days = _event_day_range(ev, tz)
            if not event_days:
                report.add_issue(translate("Check the start and end dates of this event."))
                continue
            valid_days = [day for day in event_days if today <= day < window_end]
            if not valid_days:
                continue

            try:
                assignment = _event_assignment(ev, role_names, translate("%(calendar)s, event %(number)s") % {
                    "calendar": cal.name, "number": event_no,
                }, shared_role=cal.shared_role)
            except ValueError as exc:
                invalid_roles.setdefault(str(exc), []).append(valid_days[0])
                continue

            slack_uid, email = _extract_id_from_description(assignment.description)
            if not slack_uid and email:
                slack_uid = email_to_slack_user(slack_client, email)
            if not slack_uid:
                report.add_issue(
                    translate("Check the Slack ID or email in event %(number)s of %(calendar)s.")
                    % {"calendar": cal.name, "number": event_no}
                )
                continue

            if cal.shared_role:
                first, last = _event_interval(ev, tz)
                intervals[cal].add((first, last, slack_uid))
                continue
            # A custom title can contain private notes unrelated to the duty officer.
            label = "" if assignment.explicit_role else (ev.get("summary") or "").strip()
            name = _guess_display_name(assignment.description) or label or slack_uid
            role = assignment.role
            for day in valid_days:
                if (day, role) in slots:
                    report.add_issue(
                        f"{cal.name}: " + translate("duplicate date and role (%(day)s %(role)s)")
                        % {"day": day, "role": role}
                    )
                    continue
                slots[(day, role)] = slack_uid, name, cal.name

        for reason, dates in invalid_roles.items():
            days = sorted(set(dates))
            if len(days) > 2 and (days[-1] - days[0]).days == len(days) - 1:
                affected = f"{days[0]} – {days[-1]}"
            else:
                affected = ", ".join(map(str, days))
            report.add_issue(translate(
                "%(calendar)s · Events with invalid roles: %(count)s. Dates: %(dates)s. %(reason)s"
            ) % {"calendar": cal.name, "count": len(dates), "dates": affected, "reason": reason})

    return report, partial(
        _apply_calendars, team, report, slots, intervals, today, window_end, allow_empty,
        has_daily=any(not calendar.shared_role for calendar in calendars),
    )


def _apply_intervals(
    calendar: DutyCalendar, desired: set[ShiftKey], report: RosterSyncReport,
    start: datetime, end: datetime, allow_empty: bool,
) -> None:
    current = calendar.shifts.filter(starts_at__lt=end, ends_at__gt=start).select_related("member")
    existing = {(s.starts_at, s.ends_at, s.member.slack_user_id): s.pk for s in current}
    if existing and not desired and not allow_empty:
        report.add_issue(f"{calendar.name}: " + translate(
            "No shifts found. To remove shifts from this source, confirm an empty schedule."
        ))
        return

    members = {}
    for uid in sorted({key[2] for key in desired}):
        member = _resolve_or_create_member(calendar.team, uid, uid, report)
        if not member.is_active:
            report.add_issue(f"{calendar.name}: " + translate("This duty officer is inactive."))
            return
        members[uid] = member

    obsolete = [existing[key] for key in existing.keys() - desired]
    if obsolete:
        deleted, _ = calendar.shifts.filter(pk__in=obsolete).delete()
        report.deleted += deleted
    additions = [
        DutyCalendarShift(calendar=calendar, starts_at=first, ends_at=last, member=members[uid])
        for first, last, uid in sorted(desired - existing.keys())
    ]
    DutyCalendarShift.objects.bulk_create(additions)
    report.created += len(additions)


def _apply_calendars(
    team: Team, report: RosterSyncReport, slots: dict[tuple[date, str], tuple[str, str, str]],
    intervals: dict[DutyCalendar, set[ShiftKey]], today: date, window_end: date, allow_empty: bool,
    *, has_daily: bool,
) -> None:
    desired: dict[tuple[date, str], DutyMember] = {}
    for key, (slack_uid, name, calendar_name) in slots.items():
        member = _resolve_or_create_member(team, slack_uid, name, report)
        if not member.is_active:
            report.add_issue(f"{calendar_name}: " + translate("This duty officer is inactive."))
            continue
        desired[key] = member

    report.matched = len(desired) + sum(map(len, intervals.values()))
    # Daily rows predate per-calendar ownership. A shared calendar cannot confirm their removal.
    empty_daily = not desired and (has_daily or not report.matched)
    if not report.errors and empty_daily and not allow_empty and DutyRosterEntry.objects.filter(
        team=team, source=DutyRosterEntrySource.GCAL, date__gte=today, date__lt=window_end,
    ).exists():
        report.add_issue(translate(
            "No shifts found. To remove shifts from this source, confirm an empty schedule."
        ))
    if report.errors:
        return
    tz = team_timezone(team)
    for calendar, shifts in intervals.items():
        _apply_intervals(calendar, shifts, report, datetime.combine(today, time.min, tz),
                         datetime.combine(window_end, time.min, tz), allow_empty)
    if report.errors:
        return
    for (day, role), member in desired.items():
        _upsert_gcal_entry(team, day, role, member, report)

    # An incomplete read cannot establish that a shift was removed.
    if report.errors:
        return

    stale = DutyRosterEntry.objects.filter(
        team=team,
        source=DutyRosterEntrySource.GCAL,
        date__gte=today,
        date__lt=window_end,
    )
    for entry in stale:
        if (entry.date, entry.role) not in desired:
            # Check ownership again in case a manual replacement won the race.

            deleted_count, _ = DutyRosterEntry.objects.filter(
                pk=entry.pk, source=DutyRosterEntrySource.GCAL
            ).delete()
            report.deleted += deleted_count

    report.outcome = "success"


def sync_all_teams(days_ahead: int = DEFAULT_DAYS_AHEAD) -> dict[str, RosterSyncReport]:
    """Refresh teams independently so one failed calendar cannot block the others."""
    reports: dict[str, RosterSyncReport] = {}
    for team in Team.objects.all():
        try:
            reports[team.trigger] = sync_team_roster(team, days_ahead=days_ahead)
        except Exception as exc:  # noqa: BLE001
            logger.warning("gcal_sync: unexpected error syncing team=%s error=%s", team.trigger, type(exc).__name__)
            reports[team.trigger] = RosterSyncReport(outcome="failed", errors=["Unexpected synchronization failure"])
    return reports
