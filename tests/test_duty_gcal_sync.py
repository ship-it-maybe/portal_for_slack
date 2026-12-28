"""Synchronize the duty roster from Google Calendar.

Mock Calendar at the provider's service boundary with a fake
`events().list().execute()` chain, avoiding network and authentication. Slack
email lookup is mocked at its service boundary as well.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

import pytest
from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from django.test import Client, override_settings
from django.urls import reverse
from freezegun import freeze_time
from google.auth.exceptions import GoogleAuthError

from core.models import DutyCalendar, DutyMember, DutyRosterEntry, DutyRosterEntrySource, Team, TeamMembership
from core.services.duty import gcal_sync
from core.services.duty.gcal_sync import (
    RosterSyncReport,
    _event_day_range,
    _guess_display_name,
    _role_slug,
    sync_all_teams,
    sync_team_roster,
)

pytestmark = pytest.mark.django_db


@freeze_time("2026-07-20 09:00:00")
def test_partial_refresh_keeps_last_success(monkeypatch):
    from django.core.cache import cache
    from core.services.duty.sync_status import sync_status

    cache.clear()
    team = _team()
    _calendar(team)
    event = {"summary": "docs", "description": "U12345678",
             "start": {"date": "2026-07-20"}, "end": {"date": "2026-07-21"}}
    _install_fake_provider(monkeypatch, _FakeService({"cal1@group.calendar.google.com": [event]}))
    assert sync_team_roster(team).outcome == "success"
    complete = sync_status(team, "gcal").last_complete_at
    with freeze_time("2026-07-20 10:00:00"):
        _install_fake_provider(monkeypatch, _FakeService({}, {
            "cal1@group.calendar.google.com": GoogleAuthError("private@example.com token"),
        }))
        assert sync_team_roster(team).outcome == "failed"
        status = sync_status(team, "gcal")
        assert status.last_complete_at == complete
        assert status.attempted_at > complete
        assert DutyRosterEntry.objects.filter(team=team, role="docs").exists()
        assert "private@example.com" not in str(status)
    event["description"] = "unresolved"
    _install_fake_provider(monkeypatch, _FakeService({"cal1@group.calendar.google.com": [event]}))
    assert sync_team_roster(team).outcome == "partial"
    assert sync_status(team, "gcal").last_complete_at == complete
    assert DutyRosterEntry.objects.filter(team=team, role="docs").exists()
    _install_fake_provider(monkeypatch, _FakeService({}))
    assert sync_team_roster(team).outcome == "partial"
    assert DutyRosterEntry.objects.filter(team=team).exists()
    assert sync_team_roster(team, allow_empty=True).outcome == "success"
    assert sync_status(team, "gcal").matched == 0
    assert not DutyRosterEntry.objects.filter(team=team).exists()


def test_calendar_probe_reports_access_denied_without_upstream_details(monkeypatch):
    from googleapiclient.errors import HttpError
    from httplib2 import Response
    from core.services.duty.sync_status import sync_status

    team = _team()
    _calendar(team)
    denied = HttpError(Response({"status": "403"}), b"private@example.org")
    _install_fake_provider(monkeypatch, _FakeService({}, {"cal1@group.calendar.google.com": denied}))
    assert sync_team_roster(team, check_only=True).outcome == "failed"
    probe = sync_status(team, "gcal", check_only=True)
    assert probe.denied and "private@example.org" not in str(probe)
    assert sync_status(team, "gcal").last_complete_at is None


def test_check_only_and_configuration_invalidate_status(monkeypatch):
    from django.core.cache import cache
    from core.services.duty.sync_status import sync_status

    cache.clear()
    team = _team()
    calendar = _calendar(team)
    _install_fake_provider(monkeypatch, _FakeService({}))
    assert sync_team_roster(team, check_only=True).outcome == "success"
    probe = sync_status(team, "gcal", check_only=True)
    assert probe.check_only and probe.outcome == "success"
    assert sync_status(team, "gcal").last_complete_at is None
    sync_team_roster(team)
    assert sync_status(team, "gcal").last_complete_at is not None
    calendar.calendar_id = "changed"
    calendar.save()
    assert sync_status(team, "gcal").outcome == "unknown"
    assert sync_status(team, "gcal", check_only=True).outcome == "unknown"


# Only the in-process cache shares freezegun's clock. Redis uses its own.
@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
def test_roster_receipt_expires_after_seven_days(monkeypatch):
    from core.services.duty.sync_status import sync_status

    team = _team()
    _calendar(team)
    _install_fake_provider(monkeypatch, _FakeService({}))
    with freeze_time("2026-12-14 08:00:00"):
        sync_team_roster(team)
    with freeze_time("2026-12-21 07:59:59"):
        assert sync_status(team, "gcal").last_complete_at is not None
    with freeze_time("2026-12-21 08:00:01"):
        expired = sync_status(team, "gcal")
        assert expired.outcome == "unknown" and expired.last_complete_at is None


def test_scheduled_read_publishes_status_and_cache_failure_is_unknown(monkeypatch):
    from core import tasks
    from core.services.duty import sync_status as history
    from django.core.cache import cache

    cache.clear()
    team = _team()
    _calendar(team)
    _install_fake_provider(monkeypatch, _FakeService({}))
    tasks.gcal_roster_sync_tick()
    assert history.sync_status(team, "gcal").outcome == "success"
    cache.clear()
    def unavailable(*args, **kwargs):
        raise ConnectionError("cache unavailable")
    monkeypatch.setattr(history.cache, "get", unavailable)
    monkeypatch.setattr(history.cache, "set", unavailable)
    assert sync_team_roster(team).outcome == "success"
    assert history.sync_status(team, "gcal").outcome == "unknown"


def _team(trigger="qa", *, duty_tz="Europe/Moscow", **kw):
    return Team.objects.create(
        trigger=trigger,
        internal_channel_id=f"C_INT_{trigger}",
        created_by="t",
        duty_tz=duty_tz,
        **kw,
    )


def _calendar(team, calendar_id="cal1@group.calendar.google.com", name="Основной", **kw):
    return DutyCalendar.objects.create(team=team, name=name, calendar_id=calendar_id, **kw)


def _member(team, slack_user_id="U_MEMBER", display_name="Мария Дежурная", **kw):
    return DutyMember.objects.create(
        team=team, slack_user_id=slack_user_id, display_name=display_name, **kw
    )


def _manual_entry(team, member, on, role="default"):
    return DutyRosterEntry.objects.create(
        team=team, date=on, role=role, member=member, source=DutyRosterEntrySource.MANUAL
    )


class _FakeEventsList:
    def __init__(self, items, exc=None):
        self._items = items
        self._exc = exc

    def execute(self, num_retries=0):
        if self._exc:
            raise self._exc
        return {"items": self._items}


class _FakeEvents:
    def __init__(self, events_by_calendar, exc_by_calendar=None):
        self._map = events_by_calendar
        self._exc_map = exc_by_calendar or {}

    def list(self, calendarId, **kwargs):
        return _FakeEventsList(self._map.get(calendarId, []), self._exc_map.get(calendarId))


class _FakeService:
    def __init__(self, events_by_calendar, exc_by_calendar=None):
        self._events = _FakeEvents(events_by_calendar, exc_by_calendar)

    def events(self):
        return self._events


def _install_fake_provider(monkeypatch, service):
    class _FakeProvider:
        def __init__(self, slack_client):
            pass

        def build_service(self):
            return service

    monkeypatch.setattr(gcal_sync, "GoogleCalendarDutyProvider", _FakeProvider)


class TestEventDayRange:
    def test_all_day_single_day(self):
        event = {"start": {"date": "2026-07-11"}, "end": {"date": "2026-07-12"}}
        assert _event_day_range(event, gcal_sync.team_timezone(_UnsavedTeam())) == [date(2026, 7, 11)]

    def test_all_day_multi_day_range(self):
        event = {"start": {"date": "2026-07-11"}, "end": {"date": "2026-07-14"}}
        days = _event_day_range(event, gcal_sync.team_timezone(_UnsavedTeam()))
        assert days == [date(2026, 7, 11), date(2026, 7, 12), date(2026, 7, 13)]

    def test_timed_event_single_day_utc(self):
        from zoneinfo import ZoneInfo

        event = {
            "start": {"dateTime": "2026-07-11T10:00:00+00:00"},
            "end": {"dateTime": "2026-07-11T18:00:00+00:00"},
        }
        assert _event_day_range(event, ZoneInfo("UTC")) == [date(2026, 7, 11)]

    def test_timed_event_crosses_midnight_in_team_tz(self):
        """Use the team-local date when a UTC event crosses local midnight."""
        from zoneinfo import ZoneInfo

        event = {
            "start": {"dateTime": "2026-07-11T22:00:00+00:00"},
            "end": {"dateTime": "2026-07-11T23:00:00+00:00"},
        }
        assert _event_day_range(event, ZoneInfo("Europe/Moscow")) == [date(2026, 7, 12)]

    def test_timed_event_ending_exactly_midnight_is_exclusive(self):
        """Treat an end exactly at midnight as an exclusive day boundary."""
        from zoneinfo import ZoneInfo

        event = {
            "start": {"dateTime": "2026-07-11T20:00:00+03:00"},
            "end": {"dateTime": "2026-07-12T00:00:00+03:00"},
        }
        assert _event_day_range(event, ZoneInfo("Europe/Moscow")) == [date(2026, 7, 11)]

    def test_missing_start_or_end_returns_empty(self):
        assert _event_day_range({}, gcal_sync.team_timezone(_UnsavedTeam())) == []


class _UnsavedTeam:
    """Minimal team double for timezone logic that does not require the database."""

    duty_tz = "UTC"


class TestRoleSlug:
    def test_summary_to_slug(self):
        assert _role_slug("On-call Backend") == "on-call-backend"

    def test_empty_summary_defaults(self):
        assert _role_slug("") == "default"
        assert _role_slug(None) == "default"

    def test_long_role_is_rejected(self):
        with pytest.raises(ValueError):
            _role_slug("a" * 60)


class TestGuessDisplayName:
    def test_name_on_first_line_before_id(self):
        assert _guess_display_name("Иван Иванов\nU0TESTUSER1") == "Иван Иванов"

    def test_first_line_is_identifier_no_name(self):
        assert _guess_display_name("<@U0TESTUSER1>") == ""
        assert _guess_display_name("U0TESTUSER1") == ""
        assert _guess_display_name("user@example.org") == ""

    def test_empty_description(self):
        assert _guess_display_name(None) == ""
        assert _guess_display_name("") == ""


def test_no_active_calendars_is_noop_and_never_calls_gcal(monkeypatch):
    t = _team()

    def _boom(*a, **k):
        raise AssertionError("GCal не должен вызываться без активных календарей")

    monkeypatch.setattr(gcal_sync, "GoogleCalendarDutyProvider", _boom)

    report = sync_team_roster(t)
    assert report == RosterSyncReport(outcome="not_configured")


def test_all_day_event_creates_gcal_entry(monkeypatch):
    t = _team()
    _calendar(t)
    _member(t, slack_user_id="U10000001", display_name="Аня")
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "On-call backend",
                "description": "U10000001",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.created == 1
    assert report.updated == 0
    assert report.errors == []
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="on-call-backend")
    assert entry.member.slack_user_id == "U10000001"
    assert entry.source == DutyRosterEntrySource.GCAL


def test_multi_day_event_creates_entry_per_day(monkeypatch):
    t = _team()
    _calendar(t)
    _member(t, slack_user_id="U10000001")
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "U10000001",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-14"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.created == 3
    days = set(DutyRosterEntry.objects.filter(team=t).values_list("date", flat=True))
    assert days == {date(2026, 7, 11), date(2026, 7, 12), date(2026, 7, 13)}


def test_manual_entry_never_touched_by_sync(monkeypatch):
    t = _team()
    _calendar(t)
    manual_member = _member(t, slack_user_id="UMANUAL001", display_name="Ручной")
    gcal_member = _member(t, slack_user_id="UGCAL00001", display_name="Из календаря")
    _manual_entry(t, manual_member, on=date(2026, 7, 11), role="default")

    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "UGCAL00001",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.created == 0
    assert report.updated == 0
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member_id == manual_member.id
    assert entry.source == DutyRosterEntrySource.MANUAL
    assert gcal_member.roster_entries.count() == 0


def test_sheet_entry_never_touched_by_gcal_sync(monkeypatch):
    """Calendar sync must not overwrite an entry owned by the Sheets source.

    Ownership checks must reject every non-Calendar source, not only manual
    entries, now that the roster supports more than two sources.
    """
    t = _team()
    _calendar(t)
    sheet_member = _member(t, slack_user_id="USHEET0001", display_name="Из таблицы")
    _member(t, slack_user_id="UGCAL00001", display_name="Из календаря")
    DutyRosterEntry.objects.create(
        team=t, date=date(2026, 7, 11), role="default", member=sheet_member,
        source=DutyRosterEntrySource.SHEET,
    )

    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "UGCAL00001",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.created == 0
    assert report.updated == 0
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member_id == sheet_member.id
    assert entry.source == DutyRosterEntrySource.SHEET


def test_existing_gcal_entry_updated_when_member_changes(monkeypatch):
    t = _team()
    _calendar(t)
    old = _member(t, slack_user_id="UOLD000001")
    new = _member(t, slack_user_id="UNEW000001")
    DutyRosterEntry.objects.create(
        team=t, date=date(2026, 7, 11), role="default", member=old, source=DutyRosterEntrySource.GCAL
    )
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "UNEW000001",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.created == 0
    assert report.updated == 1
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member_id == new.id
    assert entry.source == DutyRosterEntrySource.GCAL


def _blind_filter_for_first_n_calls(real_filter, n, calls):
    def _wrapped(*args, **kwargs):
        # Simulate an insert between the slot lookup and save, after both roster snapshots.
        if "date" not in kwargs or "role" not in kwargs:
            return real_filter(*args, **kwargs)
        calls["n"] += 1
        if calls["n"] <= n:
            return DutyRosterEntry.objects.none()
        return real_filter(*args, **kwargs)

    return _wrapped


def test_upsert_concurrent_insert_race_falls_back_to_update_no_crash(monkeypatch):
    t = _team()
    old = _member(t, slack_user_id="UOLD000001")
    new = _member(t, slack_user_id="UNEW000001")
    # A concurrent beat tick or manual sync has already inserted the row.
    DutyRosterEntry.objects.create(
        team=t, date=date(2026, 7, 11), role="default", member=old,
        source=DutyRosterEntrySource.GCAL,
    )

    real_filter = DutyRosterEntry.objects.filter
    calls = {"n": 0}
    monkeypatch.setattr(
        DutyRosterEntry.objects, "filter", _blind_filter_for_first_n_calls(real_filter, 1, calls)
    )

    report = RosterSyncReport()
    gcal_sync._upsert_gcal_entry(t, date(2026, 7, 11), "default", new, report)

    assert report.errors == []
    assert report.created == 0
    assert report.updated == 1
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member_id == new.id


def test_upsert_concurrent_insert_race_still_respects_manual_entry(monkeypatch):
    """Race recovery must preserve a manual row inserted by the competitor."""
    t = _team()
    manual_member = _member(t, slack_user_id="UMANUAL001")
    gcal_member = _member(t, slack_user_id="UGCAL00001")
    _manual_entry(t, manual_member, on=date(2026, 7, 11), role="default")

    real_filter = DutyRosterEntry.objects.filter
    calls = {"n": 0}
    monkeypatch.setattr(
        DutyRosterEntry.objects, "filter", _blind_filter_for_first_n_calls(real_filter, 1, calls)
    )

    report = RosterSyncReport()
    gcal_sync._upsert_gcal_entry(t, date(2026, 7, 11), "default", gcal_member, report)

    assert report.errors == []
    assert report.created == 0
    assert report.updated == 0
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member_id == manual_member.id
    assert entry.source == DutyRosterEntrySource.MANUAL


def test_upsert_gcal_entry_toctou_race_manual_edit_wins(monkeypatch):
    """A manual edit committed during Calendar upsert must win the TOCTOU race.

    Mutate ownership immediately before the conditional update. The update's
    Calendar-source predicate must then match no rows and preserve the edit.
    """
    t = _team()
    gcal_member = _member(t, slack_user_id="UGCALMEM01", display_name="Из календаря")
    new_gcal_member = _member(t, slack_user_id="UGCALMEM02", display_name="Новый из календаря")
    entry = DutyRosterEntry.objects.create(
        team=t, date=date(2026, 7, 11), role="default", member=gcal_member,
        source=DutyRosterEntrySource.GCAL,
    )

    real_conditional_update = gcal_sync.conditional_update

    def _racy_conditional_update(queryset, **fields):
        # Commit a manual edit after the initial ownership read but before the
        # conditional update.
        DutyRosterEntry.objects.filter(pk=entry.pk).update(
            source=DutyRosterEntrySource.MANUAL
        )
        return real_conditional_update(queryset, **fields)

    monkeypatch.setattr(gcal_sync, "conditional_update", _racy_conditional_update)

    report = RosterSyncReport()
    gcal_sync._upsert_gcal_entry(t, date(2026, 7, 11), "default", new_gcal_member, report)

    entry.refresh_from_db()
    assert entry.source == DutyRosterEntrySource.MANUAL
    assert entry.member_id == gcal_member.id  # the sync preserved the manual edit
    assert report.updated == 0


def test_sync_team_roster_survives_concurrent_insert_race_end_to_end(monkeypatch):
    """The public team sync must contain the concurrent insert race."""
    t = _team()
    _calendar(t)
    old = _member(t, slack_user_id="UOLD000001")
    _member(t, slack_user_id="UNEW000001")
    DutyRosterEntry.objects.create(
        team=t, date=date(2026, 7, 11), role="default", member=old,
        source=DutyRosterEntrySource.GCAL,
    )
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "UNEW000001",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    real_filter = DutyRosterEntry.objects.filter
    calls = {"n": 0}
    monkeypatch.setattr(
        DutyRosterEntry.objects, "filter", _blind_filter_for_first_n_calls(real_filter, 1, calls)
    )

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert calls["n"] >= 2
    assert report.errors == []
    assert report.updated == 1
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member.slack_user_id == "UNEW000001"


def test_stale_gcal_entry_deleted_when_event_disappears(monkeypatch):
    t = _team()
    _calendar(t)
    m = _member(t, slack_user_id="U10000001")
    DutyRosterEntry.objects.create(
        team=t, date=date(2026, 7, 11), role="default", member=m, source=DutyRosterEntrySource.GCAL
    )
    service = _FakeService({"cal1@group.calendar.google.com": []})
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t, allow_empty=True)

    assert report.deleted == 1
    assert not DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 11)).exists()


def test_stale_delete_toctou_manual_edit_survives_concurrent_sync(monkeypatch):
    """A manual edit committed during stale deletion must survive.

    Mirrors the same fix in sheet_sync: stale-delete in `sync_team_roster`
    used to remove rows with a bare `entry.delete()` (DELETE WHERE id=pk)
    WITHOUT checking `source` in the DELETE itself — unlike the update path
    above (`test_upsert_gcal_entry_toctou_race_manual_edit_wins`), which was
    already claim-then-act. The race: between the SELECT of the stale set
    (source=gcal) and the DELETE, a concurrent manual edit
    (`duty_page_assign_cell_view`) flips the same row to source=manual — a
    bare DELETE would silently remove it. The fix is a conditional DELETE
    with `source=GCAL` in the WHERE clause, symmetric to the claim above;
    rowcount=0 on a row that is no longer gcal-owned.

    Selection may identify a Calendar-owned stale row, but ownership can change
    before deletion. A source-qualified delete must then affect zero rows rather
    than remove the newly manual entry.
    """
    t = _team()
    _calendar(t)
    gcal_member = _member(t, slack_user_id="UGCALMEM01", display_name="Из календаря")
    manual_member = _member(t, slack_user_id="UMANUALMEM", display_name="Ручной")
    victim = DutyRosterEntry.objects.create(
        team=t, date=date(2026, 7, 11), role="default", member=gcal_member,
        source=DutyRosterEntrySource.GCAL,
    )
    # The missing Calendar event makes this entry a stale-deletion candidate.
    service = _FakeService({"cal1@group.calendar.google.com": []})
    _install_fake_provider(monkeypatch, service)

    real_filter = DutyRosterEntry.objects.filter

    def _racing_filter(*a, **kw):
        # Intercept the source-qualified delete, not the initial stale selection,
        # and commit a manual edit between those two operations.
        if kw.get("pk") == victim.pk and kw.get("source") == DutyRosterEntrySource.GCAL:
            DutyRosterEntry.objects.filter(pk=victim.pk).update(
                source=DutyRosterEntrySource.MANUAL, member=manual_member
            )
        return real_filter(*a, **kw)

    monkeypatch.setattr(DutyRosterEntry.objects, "filter", _racing_filter)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t, allow_empty=True)

    survivor = DutyRosterEntry.objects.filter(
        team=t, date=date(2026, 7, 11), role="default"
    ).first()
    assert survivor is not None, (
        f"Cleanup removed a shift changed to manual during the transaction ({report})"
    )
    assert survivor.source == DutyRosterEntrySource.MANUAL
    assert survivor.member_id == manual_member.id
    assert report.deleted == 0  # the qualified delete affected no owned row


def test_deletion_does_not_touch_manual_entries(monkeypatch):
    t = _team()
    _calendar(t)
    m = _member(t, slack_user_id="U10000001")
    _manual_entry(t, m, on=date(2026, 7, 12), role="default")
    service = _FakeService({"cal1@group.calendar.google.com": []})
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.deleted == 0
    assert DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 12)).exists()


def test_sync_is_idempotent_on_repeat_run(monkeypatch):
    t = _team()
    _calendar(t)
    _member(t, slack_user_id="U10000001")
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "U10000001",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        first = sync_team_roster(t)
        second = sync_team_roster(t)

    assert first.created == 1
    assert (second.created, second.updated, second.deleted) == (0, 0, 0)


def test_auto_creates_unknown_duty_member(monkeypatch):
    t = _team()
    _calendar(t)
    assert DutyMember.objects.filter(team=t).count() == 0
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "Новый Дежурный\nUUNKNOWN01",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.members_created == 1
    member = DutyMember.objects.get(team=t, slack_user_id="UUNKNOWN01")
    assert member.is_active is True
    assert member.display_name == "Новый Дежурный"
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11))
    assert entry.member_id == member.id


def test_auto_created_duty_member_log_does_not_leak_slack_id_or_real_name(monkeypatch, caplog):
    """auto-create DutyMember used to log the raw Slack ID and real name
    (from Google Calendar) at INFO. The DB still stores the real values
    (the feature needs them) — only the log is pseudonymized."""
    import logging

    t = _team()
    _calendar(t)
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "Секретное Имя\nUSECRET99",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    app_logger = logging.getLogger("support_comms")
    previous_level = app_logger.level
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    caplog.set_level(logging.INFO)
    try:
        with freeze_time("2026-07-11 08:00:00"):
            sync_team_roster(t)
    finally:
        app_logger.removeHandler(caplog.handler)
        app_logger.setLevel(previous_level)

    member = DutyMember.objects.get(team=t, slack_user_id="USECRET99")
    assert member.display_name == "Секретное Имя"  # database data is unchanged

    logged_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "USECRET99" not in logged_text
    assert "Секретное Имя" not in logged_text
    assert "auto-created DutyMember" in logged_text


@pytest.mark.django_db(transaction=True)
def test_resolve_or_create_member_autocreate_race_returns_concurrent_member():
    """Return the member inserted by a competitor during automatic creation.

    Mirrors the same fix in sheet_sync: between "not found" and `.create()`
    in `_resolve_or_create_member`, a concurrent sync could insert
    (team, slack_uid) first — a bare `.create()` would hit
    `uniq_duty_member_team_slack_user_id` with an IntegrityError and fail
    the ENTIRE sync run. The fix is `get_or_create`, which re-reads on its
    own after losing the insert race.

    A real worker thread with its own database connection commits the competing
    row before this transaction attempts the same unique pair. `get_or_create`
    must recover from the lost insert race by reading that committed row without
    failing the overall sync.
    """
    import threading
    import unittest.mock as mock

    t = _team(trigger="qa-race")
    real_save = DutyMember.save
    call_state = {"n": 0}
    concurrent_member: dict = {}

    def _racing_save(self, *a, **kw):
        if (
            call_state["n"] == 0
            and getattr(self, "slack_user_id", None) == "URACEUSER1"
            and self.team_id == t.id
        ):
            call_state["n"] += 1

            def _concurrent_insert():
                from django.db import connections

                try:
                    concurrent_member["obj"] = DutyMember.objects.create(
                        team=t,
                        slack_user_id="URACEUSER1",
                        display_name="Конкурент",
                        is_active=True,
                    )
                finally:
                    connections.close_all()

            th = threading.Thread(target=_concurrent_insert)
            th.start()
            th.join()
        return real_save(self, *a, **kw)

    report = RosterSyncReport()
    with mock.patch.object(DutyMember, "save", _racing_save):
        member = gcal_sync._resolve_or_create_member(t, "URACEUSER1", "default", report)

    assert member is not None
    assert member.id == concurrent_member["obj"].id
    assert DutyMember.objects.filter(team=t, slack_user_id="URACEUSER1").count() == 1
    assert report.members_created == 0  # the competitor owns the created row
    assert report.errors == []


def test_event_entirely_before_window_does_not_create_orphan_member(monkeypatch):
    t = _team()
    _calendar(t)
    assert DutyMember.objects.filter(team=t).count() == 0
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "Прошлый Дежурный\nUPAST00001",
                "start": {"date": "2026-07-01"},
                "end": {"date": "2026-07-02"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.members_created == 0
    assert report.created == 0
    assert not DutyMember.objects.filter(team=t, slack_user_id="UPAST00001").exists()


def test_event_entirely_after_window_does_not_create_orphan_member(monkeypatch):
    t = _team()
    _calendar(t)
    assert DutyMember.objects.filter(team=t).count() == 0
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "Будущий Дежурный\nUFUTURE01",
                # The default 14-day window from July 11 ends before this event.
                "start": {"date": "2026-09-01"},
                "end": {"date": "2026-09-02"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.members_created == 0
    assert report.created == 0
    assert not DutyMember.objects.filter(team=t, slack_user_id="UFUTURE01").exists()


def test_event_no_identifier_and_outside_window_is_silently_skipped(monkeypatch):
    """Skip member resolution for an unidentifiable event outside the window.

    Because the event cannot affect the current roster, it should not add a
    report error either.
    """
    t = _team()
    _calendar(t)
    monkeypatch.setattr(gcal_sync, "email_to_slack_user", lambda *a, **k: None)
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "просто текст без идентификатора",
                "start": {"date": "2026-09-01"},
                "end": {"date": "2026-09-02"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.errors == []
    assert DutyRosterEntry.objects.filter(team=t).count() == 0


def test_email_in_description_resolved_via_slack_lookup(monkeypatch):
    t = _team()
    _calendar(t)
    lookup = MagicMock(return_value="U_FROM_EMAIL")
    monkeypatch.setattr(gcal_sync, "email_to_slack_user", lookup)
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "duty@example.com",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    lookup.assert_called_once()
    assert lookup.call_args.args[1] == "duty@example.com"
    assert report.members_created == 1
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11))
    assert entry.member.slack_user_id == "U_FROM_EMAIL"


def test_event_without_resolvable_identifier_is_skipped_with_error(monkeypatch):
    t = _team()
    _calendar(t)
    monkeypatch.setattr(gcal_sync, "email_to_slack_user", lambda *a, **k: None)
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "просто текст без идентификатора",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.created == 0
    assert len(report.errors) == 1
    assert DutyRosterEntry.objects.filter(team=t).count() == 0


def test_network_error_on_one_calendar_does_not_block_others(monkeypatch):
    t = _team()
    _calendar(t, calendar_id="bad@group.calendar.google.com", name="Битый")
    _calendar(t, calendar_id="good@group.calendar.google.com", name="Живой")
    _member(t, slack_user_id="U10000001")
    service = _FakeService(
        {
            "good@group.calendar.google.com": [
                {
                    "summary": "default",
                    "description": "U10000001",
                    "start": {"date": "2026-07-11"},
                    "end": {"date": "2026-07-12"},
                }
            ]
        },
        exc_by_calendar={"bad@group.calendar.google.com": ConnectionError("boom")},
    )
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        report = sync_team_roster(t)

    assert report.created == 0
    assert len(report.errors) == 1
    assert not DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 11)).exists()


@pytest.mark.parametrize("unreadable", [True, False], ids=["fetch-failed", "missing-assignee"])
def test_partial_calendar_preserves_previous_shifts_until_complete_refresh(monkeypatch, unreadable):
    team = _team()
    first = _calendar(team)
    second = _calendar(team, name="Backup", calendar_id="cal2@group.calendar.google.com")
    member = _member(team, slack_user_id="U10000001")
    previous = DutyRosterEntry.objects.create(
        team=team, member=member, date=date(2026, 7, 11), role="editor", source=DutyRosterEntrySource.GCAL
    )
    shift = {"summary": "editor", "start": {"date": "2026-07-11"}, "end": {"date": "2026-07-12"}}
    events = {
        first.calendar_id: [shift],
        second.calendar_id: [dict(shift, summary="help", description=member.slack_user_id)],
    }
    errors = {first.calendar_id: TimeoutError("offline")} if unreadable else {}
    with freeze_time("2026-07-11 08:00:00"):
        _install_fake_provider(monkeypatch, _FakeService(events, exc_by_calendar=errors))
        partial = sync_team_roster(team)
        assert partial.errors and partial.created == 0
        assert partial.deleted == 0
        assert DutyRosterEntry.objects.filter(pk=previous.pk, member=member).exists()

        events[first.calendar_id] = []
        _install_fake_provider(monkeypatch, _FakeService(events))
        complete = sync_team_roster(team)
        assert not complete.errors and complete.deleted == 1
        assert not DutyRosterEntry.objects.filter(pk=previous.pk).exists()


def test_auth_error_is_fail_open_and_does_not_touch_existing_entries(monkeypatch):
    t = _team()
    _calendar(t)
    m = _member(t, slack_user_id="U10000001")
    _manual_entry(t, m, on=date(2026, 7, 11))

    class _RaisingProvider:
        def __init__(self, slack_client):
            pass

        def build_service(self):
            raise GoogleAuthError("bad creds")

    monkeypatch.setattr(gcal_sync, "GoogleCalendarDutyProvider", _RaisingProvider)

    report = sync_team_roster(t)

    assert report.created == 0
    assert len(report.errors) == 1
    assert DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 11)).exists()


def test_google_not_configured_service_none_is_noop(monkeypatch):
    t = _team()
    _calendar(t)

    class _UnconfiguredProvider:
        def __init__(self, slack_client):
            pass

        def build_service(self):
            return None

    monkeypatch.setattr(gcal_sync, "GoogleCalendarDutyProvider", _UnconfiguredProvider)

    report = sync_team_roster(t)
    assert report == RosterSyncReport(outcome="credentials_missing")


def test_sync_all_teams_isolates_per_team_failures(monkeypatch):
    t_ok = _team("ok")
    t_boom = _team("boom")
    _calendar(t_ok)
    _member(t_ok, slack_user_id="U10000001")
    _calendar(t_boom)

    real_sync = gcal_sync.sync_team_roster

    def _flaky(team, days_ahead=gcal_sync.DEFAULT_DAYS_AHEAD):
        if team.trigger == "boom":
            raise RuntimeError("kaboom")
        return real_sync(team, days_ahead=days_ahead)

    monkeypatch.setattr(gcal_sync, "sync_team_roster", _flaky)
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "U10000001",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    with freeze_time("2026-07-11 08:00:00"):
        reports = sync_all_teams()

    assert reports["ok"].created == 1
    assert reports["boom"].errors


def test_gcal_roster_sync_registered_in_beat_schedule():
    from core.celery import application

    entry = application.conf.beat_schedule["gcal_roster_sync"]
    assert entry["task"] == "core.tasks.gcal_roster_sync_tick"


def test_gcal_roster_sync_tick_calls_sync_all_teams(monkeypatch):
    from core import tasks

    called = MagicMock(return_value={})
    monkeypatch.setattr("core.services.duty.gcal_sync.sync_all_teams", called)

    tasks.gcal_roster_sync_tick()

    called.assert_called_once()


def test_duty_roster_gcal_sync_view_requires_login():
    c = Client()
    resp = c.get(reverse("admin:duty_roster_gcal_sync"))
    assert resp.status_code in (302, 403)


def test_duty_roster_gcal_sync_view_get_200():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_roster_gcal_sync"))
    assert resp.status_code == 200


def test_duty_roster_gcal_sync_view_post_runs_sync_and_shows_report(monkeypatch):
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team()
    _calendar(t)
    _member(t, slack_user_id="U10000001", display_name="Аня")
    service = _FakeService({
        "cal1@group.calendar.google.com": [
            {
                "summary": "default",
                "description": "U10000001",
                "start": {"date": "2026-07-11"},
                "end": {"date": "2026-07-12"},
            }
        ]
    })
    _install_fake_provider(monkeypatch, service)

    c = Client()
    c.force_login(su)
    with freeze_time("2026-07-11 08:00:00"):
        resp = c.post(reverse("admin:duty_roster_gcal_sync"), {"team": t.id})

    assert resp.status_code == 200
    assert DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 11)).exists()


def test_duty_roster_gcal_sync_view_integrity_error_shows_message_not_500(monkeypatch):
    """Render an actionable admin message if an integrity race escapes the service."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team()

    def _boom(team, days_ahead=gcal_sync.DEFAULT_DAYS_AHEAD):
        raise IntegrityError('duplicate key value violates unique constraint "uniq_duty_roster_team_date_role"')

    monkeypatch.setattr("core.dashboards.sync_team_roster", _boom)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:duty_roster_gcal_sync"), {"team": t.id})

    assert resp.status_code == 200
    rendered_messages = [str(m) for m in resp.context["messages"]]
    # The configured Russian locale must render the translated operator message.
    assert any("Уже выполняется другая синхронизация" in m for m in rendered_messages)


def test_duty_roster_gcal_sync_view_team_field_scoped_for_lead():
    """Grant model permissions so the test isolates row-level team filtering."""
    u = User.objects.create_user("lead", password="x", is_staff=True)
    u.user_permissions.set(Permission.objects.all())
    t1 = _team("a")
    _team("b")  # must not appear in the lead's scoped queryset
    TeamMembership.objects.create(user=u, team=t1)

    c = Client()
    c.force_login(u)
    resp = c.get(reverse("admin:duty_roster_gcal_sync"))
    assert resp.status_code == 200
    form = resp.context["form"]
    team_ids = set(form.fields["team"].queryset.values_list("id", flat=True))
    assert team_ids == {t1.id}


def test_duty_roster_entry_source_defaults_to_manual():
    t = _team()
    m = _member(t)
    entry = DutyRosterEntry.objects.create(team=t, date=date(2026, 7, 11), role="default", member=m)
    assert entry.source == DutyRosterEntrySource.MANUAL


def test_duty_roster_entry_source_rejects_invalid_choice():
    t = _team()
    m = _member(t)
    entry = DutyRosterEntry(team=t, date=date(2026, 7, 11), role="default", member=m, source="bogus")
    with pytest.raises(DjangoValidationError):
        entry.full_clean()
