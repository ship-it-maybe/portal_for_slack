"""Atomic, source-aware roster changes through real importer entry points."""
import io
from datetime import date

import pytest
from freezegun import freeze_time

from core.models import DutyCalendar, DutyMember, DutyRosterEntry, Team
from core.services.duty import gcal_sync, sheet_sync
from core.services.duty.roster_import import import_roster_csv

pytestmark = pytest.mark.django_db


def setup_roster(source="manual"):
    team = Team.objects.create(trigger="safe", internal_channel_id="C_SAFE", created_by="test",
                               duty_sheet_url="https://docs.google.com/spreadsheets/d/e/SAFE/pub?output=csv")
    old = DutyMember.objects.create(team=team, slack_user_id="U12345678", display_name="Old")
    new = DutyMember.objects.create(team=team, slack_user_id="U87654321", display_name="New")
    entry = DutyRosterEntry.objects.create(team=team, date=date(2026, 7, 20), role="default", member=old,
                                          source=source)
    return team, old, new, entry


def csv_import(team, rows, headers="date,role,slack_user_id", dry_run=False):
    return import_roster_csv(team, io.StringIO(headers + "\n" + rows), dry_run=dry_run)


@pytest.mark.parametrize("headers", ["date,roles,slack_user_id", "date,slack_user_id", "role,slack_user_id",
                                      "date,role,role,slack_user_id"])
def test_csv_invalid_headers_preserve_existing(headers):
    team, old, _, entry = setup_roster()
    report = csv_import(team, "2026-07-20,default,U87654321\n", headers)
    assert report.errors
    entry.refresh_from_db()
    assert entry.member_id == old.id


@pytest.mark.parametrize("role", ["Сеть", "!!!", "a" * 33])
def test_csv_invalid_nonempty_roles_preserve_existing(role):
    team, old, _, entry = setup_roster()
    report = csv_import(team, f"2026-07-20,{role},U87654321\n")
    assert report.errors
    entry.refresh_from_db()
    assert entry.member_id == old.id


@pytest.mark.parametrize("roles", [("default", "default"), ("Network Ops", "network-ops")])
def test_csv_duplicate_or_colliding_slots_are_atomic(roles):
    team, old, _, entry = setup_roster()
    report = csv_import(team, f"2026-07-20,{roles[0]},U87654321\n2026-07-20,{roles[1]},U12345678\n")
    assert report.errors and report.errors[-1].line == 3
    entry.refresh_from_db()
    assert entry.member_id == old.id
    assert DutyRosterEntry.objects.filter(team=team).count() == 1


def test_csv_invalid_batch_is_atomic():
    team, old, _, entry = setup_roster()
    report = csv_import(team, "2026-07-20,default,U87654321\nbroken,ops,U12345678\n")
    assert report.errors and report.created == report.updated == 0
    entry.refresh_from_db()
    assert entry.member_id == old.id


@pytest.mark.parametrize("source", ["gcal", "sheet"])
def test_csv_cannot_overwrite_synced_source(source):
    team, old, _, entry = setup_roster(source)
    report = csv_import(team, "2026-07-20,default,U87654321\n")
    assert report.errors
    entry.refresh_from_db()
    assert entry.member_id == old.id and entry.source == source


def test_csv_rejects_inactive_member():
    team, _, new, _ = setup_roster()
    new.is_active = False
    new.save()
    assert csv_import(team, "2026-07-21,default,U87654321\n").errors


def test_csv_preview_shows_before_after_and_sources_without_writes():
    team, old, new, entry = setup_roster()
    report = csv_import(team, "2026-07-20,default,U87654321\n", dry_run=True)
    assert report.changes == [{"date": "2026-07-20", "role": "default", "before": "Old", "after": "New",
                               "before_source": "manual", "after_source": "manual",
                               "before_member": old.slack_user_id, "after_member": new.slack_user_id}]
    entry.refresh_from_db()
    assert entry.member_id == old.id


@pytest.mark.parametrize("text", ["date,roles,who\n2026-07-20,default,U87654321\n",
                                    "date,role,who\n2026-07-20,Сеть,U87654321\n",
                                    "date,role,who\n2026-07-20,default,U87654321\nbad,ops,U12345678\n",
                                    "date,role,who\n2026-07-20,default,U87654321\n2026-07-20,default,U12345678\n"])
def test_sheet_invalid_read_preserves_roster(monkeypatch, text):
    team, old, _, entry = setup_roster("sheet")
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: text)
    report = sheet_sync.sync_team_sheet(team)
    assert report.errors
    entry.refresh_from_db()
    assert entry.member_id == old.id


def test_empty_sheet_requires_explicit_clear_and_preview_shows_deletes(monkeypatch):
    team, old, _, entry = setup_roster("sheet")
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\n")
    assert sheet_sync.sync_team_sheet(team).errors
    assert DutyRosterEntry.objects.filter(pk=entry.pk).exists()
    report = sheet_sync.sync_team_sheet(team, check_only=True, allow_empty=True)
    assert report.changes[0]["before"] == old.display_name
    assert report.changes[0]["after"] == ""
    assert DutyRosterEntry.objects.filter(pk=entry.pk).exists()
    assert sheet_sync.sync_team_sheet(team, allow_empty=True).deleted == 1


@freeze_time("2026-07-20 09:00:00")
@pytest.mark.parametrize("summary", ["Сеть", "a" * 33])
def test_calendar_invalid_role_preserves_roster(monkeypatch, summary):
    team, old, _, entry = setup_roster("gcal")
    DutyCalendar.objects.create(team=team, name="Duty", calendar_id="safe")
    monkeypatch.setattr(gcal_sync.GoogleCalendarDutyProvider, "build_service", lambda self: object())
    monkeypatch.setattr(gcal_sync, "_fetch_events", lambda *args: [
        {"summary": summary, "description": "U87654321", "start": {"date": "2026-07-20"},
         "end": {"date": "2026-07-21"}}])
    report = gcal_sync.sync_team_roster(team)
    assert report.errors
    entry.refresh_from_db()
    assert entry.member_id == old.id


def test_sheet_preview_http_and_explicit_clear(monkeypatch, client, django_user_model):
    from django.urls import reverse
    team, _, _, entry = setup_roster("sheet")
    client.cookies["django_language"] = "en"
    client.force_login(django_user_model.objects.create_superuser("admin", "admin@example.org", "pass"))
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\n")
    url = reverse("admin:duty_page_sync_sheet", args=[team.pk])
    response = client.post(url, {"mode": "check", "allow_empty": "1"}, follow=True)
    body = response.content.decode()
    assert "Before" in body and "After" in body and "Old" in body and "sheet" in body
    assert 'name="allow_empty"' in body
    assert DutyRosterEntry.objects.filter(pk=entry.pk).exists()
    client.post(url, {"mode": "sync", "allow_empty": "1"})
    assert not DutyRosterEntry.objects.filter(pk=entry.pk).exists()


def test_csv_preview_http_shows_change_sources(client, django_user_model):
    from django.urls import reverse
    from django.core.files.uploadedfile import SimpleUploadedFile
    team, _, _, entry = setup_roster()
    client.cookies["django_language"] = "en"
    client.force_login(django_user_model.objects.create_superuser("admin", "admin@example.org", "pass"))
    response = client.post(reverse("admin:duty_page_import_csv", args=[team.pk]), {
        "dry_run": "on", "csv_file": SimpleUploadedFile(
            "roster.csv", b"date,role,slack_user_id\n2026-07-20,default,U87654321\n")}, follow=True)
    body = response.content.decode()
    assert "Before" in body and "After" in body and "Old" in body and "New" in body
    assert 'data-before-source="manual"' in body
    entry.refresh_from_db()
    assert entry.member.display_name == "Old"


@pytest.mark.parametrize("source", ["sheet", "gcal"])
def test_invalid_source_rolls_back_auto_created_members(monkeypatch, source):
    team, _, _, entry = setup_roster(source)
    if source == "sheet":
        monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url:
                            "date,role,who\n2026-07-21,ops,U99999999\nbad,default,U87654321\n")
        report = sheet_sync.sync_team_sheet(team)
    else:
        DutyCalendar.objects.create(team=team, name="Duty", calendar_id="safe")
        monkeypatch.setattr(gcal_sync.GoogleCalendarDutyProvider, "build_service", lambda self: object())
        monkeypatch.setattr(gcal_sync, "_fetch_events", lambda *args: [
            {"summary": "ops", "description": "U99999999", "start": {"date": "2026-07-21"},
             "end": {"date": "2026-07-22"}},
            {"summary": "broken", "description": "U87654321", "start": {}, "end": {}}])
        with freeze_time("2026-07-20 09:00:00"):
            report = gcal_sync.sync_team_roster(team)
    assert report.errors and not DutyMember.objects.filter(team=team, slack_user_id="U99999999").exists()
    assert DutyRosterEntry.objects.filter(pk=entry.pk).exists()


@pytest.mark.parametrize("source", ["csv", "sheet", "gcal"])
def test_role_name_collision_on_different_dates_rejected(monkeypatch, source):
    team, _, _, _ = setup_roster(source if source != "csv" else "manual")
    if source == "csv":
        report = csv_import(team, "2026-07-21,Network Ops,U87654321\n2026-07-22,network-ops,U12345678\n")
    elif source == "sheet":
        monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url:
                            "date,role,who\n2026-07-21,Network Ops,U87654321\n2026-07-22,network-ops,U12345678\n")
        report = sheet_sync.sync_team_sheet(team)
    else:
        DutyCalendar.objects.create(team=team, name="Duty", calendar_id="safe")
        monkeypatch.setattr(gcal_sync.GoogleCalendarDutyProvider, "build_service", lambda self: object())
        monkeypatch.setattr(gcal_sync, "_fetch_events", lambda *args: [
            {"summary": name, "description": "U87654321", "start": {"date": f"2026-07-{day}"},
             "end": {"date": f"2026-07-{day + 1}"}} for day, name in [(21, "Network Ops"), (22, "network-ops")]])
        with freeze_time("2026-07-20 09:00:00"):
            report = gcal_sync.sync_team_roster(team)
    assert report.errors
    assert DutyRosterEntry.objects.filter(team=team).count() == 1


@pytest.mark.parametrize("language,expected", [
    ("en", "3: duplicate date and role"), ("ru", "3: дата и роль повторяются"),
])
def test_sheet_conflict_http_reports_line_without_saving(monkeypatch, client, django_user_model, language, expected):
    from django.urls import reverse
    team, old, _, entry = setup_roster("sheet")
    client.cookies["django_language"] = language
    client.force_login(django_user_model.objects.create_superuser("admin", "admin@example.org", "pass"))
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url:
                        "date,role,who\n2026-07-20,default,U87654321\n2026-07-20,default,U12345678\n")
    body = client.post(reverse("admin:duty_page_sync_sheet", args=[team.pk]), follow=True).content.decode()
    assert expected in body
    entry.refresh_from_db()
    assert entry.member_id == old.id


def test_preview_distinguishes_members_with_identical_display_names():
    team, old, new, entry = setup_roster()
    new.display_name = old.display_name
    new.save()
    report = csv_import(team, "2026-07-20,default,U87654321\n", dry_run=True)
    assert report.changes and report.changes[0]["before_member"] == old.slack_user_id
    assert report.changes[0]["after_member"] == new.slack_user_id
    entry.refresh_from_db()
    assert entry.member_id == old.id


@pytest.mark.parametrize("source", ["sheet", "gcal"])
def test_inactive_source_member_preserves_existing(monkeypatch, source):
    team, old, new, entry = setup_roster(source)
    new.is_active = False
    new.save()
    if source == "sheet":
        monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url:
                            "date,role,who\n2026-07-20,default,U87654321\n")
        report = sheet_sync.sync_team_sheet(team)
    else:
        DutyCalendar.objects.create(team=team, name="Duty", calendar_id="safe")
        monkeypatch.setattr(gcal_sync.GoogleCalendarDutyProvider, "build_service", lambda self: object())
        monkeypatch.setattr(gcal_sync, "_fetch_events", lambda *args: [
            {"summary": "default", "description": "U87654321", "start": {"date": "2026-07-20"},
             "end": {"date": "2026-07-21"}}])
        with freeze_time("2026-07-20 09:00:00"):
            report = gcal_sync.sync_team_roster(team)
    assert report.errors and not report.created and not report.updated and not report.deleted
    entry.refresh_from_db()
    assert entry.member_id == old.id


@freeze_time("2026-07-20 09:00:00")
def test_calendar_ignores_invalid_role_outside_sync_window(monkeypatch):
    team, _, _, _ = setup_roster("manual")
    DutyCalendar.objects.create(team=team, name="Duty", calendar_id="safe")
    monkeypatch.setattr(gcal_sync.GoogleCalendarDutyProvider, "build_service", lambda self: object())
    monkeypatch.setattr(gcal_sync, "_fetch_events", lambda *args: [
        {"summary": "Сеть", "description": "U87654321", "start": {"date": "2026-07-19"},
         "end": {"date": "2026-07-20"}}])
    report = gcal_sync.sync_team_roster(team)
    assert not report.errors
    assert report.matched == 0
