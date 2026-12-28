"""One daily assignee per role, including when a calendar has parallel events."""
from unittest.mock import MagicMock

import pytest
from django.urls import reverse
from freezegun import freeze_time

from bolt.handlers import create_request
from core.models import DutyCalendar, DutyMember, DutyRosterEntry, Team, Zone
from core.services.duty import gcal_sync, google_calendar

pytestmark = pytest.mark.django_db


def event(title, description, day=28):
    return {
        "summary": title, "description": description,
        "start": {"date": f"2026-12-{day}"}, "end": {"date": f"2026-12-{day + 1}"},
    }


@pytest.fixture
def calendar(monkeypatch):
    team = Team.objects.create(trigger="desk", internal_channel_id="C1234567890", created_by="test",
                               duty_tz="Europe/Istanbul")
    DutyCalendar.objects.create(team=team, calendar_id="demo", name="Desk", is_default=True)
    events = [
        event("Duty 1", "U11111111"),
        event("Смена поддержки", "U22222222\nrole: default"),
        event("Срочная смена", "<div>Роль: sos</div><div>U33333333</div>"),
    ]
    monkeypatch.setattr(google_calendar.GoogleCalendarDutyProvider, "build_service", lambda self: object())
    monkeypatch.setattr(gcal_sync, "_fetch_events", lambda *args: events)
    with freeze_time("2026-12-28 10:00:00"):
        yield team, events


def test_calendar_description_overrides_the_title_without_changing_legacy_roles(calendar):
    team, items = calendar
    preview = gcal_sync.sync_team_roster(team, check_only=True)
    assert preview.matched == 3 and not preview.errors
    assert not DutyMember.objects.exists()
    report = gcal_sync.sync_team_roster(team)
    assert report.changes == preview.changes
    assert dict(DutyRosterEntry.objects.values_list("role", "member__slack_user_id")) == {
        "default": "U22222222", "sos": "U33333333", "duty-1": "U11111111",
    }
    assert "role:" not in DutyMember.objects.get(slack_user_id="U22222222").display_name
    items[1]["summary"] = "Поменяли название"
    assert not gcal_sync.sync_team_roster(team).changes
    for role, uid in [("default", "U22222222"), ("sos", "U33333333"), ("duty-1", "U11111111")]:
        assert create_request._resolve_duty_best_effort(team, MagicMock(), "demo", role) == uid


@pytest.mark.parametrize("bad", [
    "role:", "role: срочно", "role: main\nроль: other", "role: duty 2", "role: " + "a" * 33,
])
def test_invalid_explicit_role_never_reverts_to_title_or_overwrites_schedule(calendar, bad):
    team, items = calendar
    old = DutyMember.objects.create(team=team, slack_user_id="U12345678")
    entry = DutyRosterEntry.objects.create(team=team, date="2026-12-28", member=old, source="gcal")
    items[:] = [event("default", "U22222222\n" + bad)]
    report = gcal_sync.sync_team_roster(team)
    assert report.errors and not report.changes and "2026-12-28" in report.issues[0]
    assert DutyRosterEntry.objects.get(pk=entry.pk).member == old
    assert DutyMember.objects.count() == 1


def test_duplicate_explicit_and_title_roles_are_not_resolved_by_calendar_order(calendar):
    team, items = calendar
    items.append(event("default", "U99999999"))
    report = gcal_sync.sync_team_roster(team)
    assert report.errors and "default" in report.issues[0] and "2026-12-28" in report.issues[0]
    assert not DutyRosterEntry.objects.exists()


def test_admin_groups_future_role_errors_and_shows_actual_route_keys(calendar, client, django_user_model):
    team, items = calendar
    Zone.objects.create(team=team, name="Help", duty_role="editor")
    items.extend(event("Личные данные", "U88888888", 29 + n % 2) for n in range(23))
    client.force_login(django_user_model.objects.create_superuser("root", "", "unused"))
    client.cookies["django_language"] = "ru"
    res = client.post(reverse("admin:duty_page_sync_gcal", args=[team.pk]), {"mode": "check"}, follow=True)
    assert res.status_code == 200
    section = res.content.decode().split('id="source-gcal"')[1].split("</section>")[0]
    assert "editor" in section and "role: " in section and "14" in section
    assert "идентификатор календаря" in section and "Calendar ID" not in section
    assert section.count("<li>") == 1 and "23" in section
    assert "Общая роль" in section.split("<li>")[1].split("</li>")[0]
    assert "2026-12-29" in section and "2026-12-30" in section
    assert "Личные данные" not in section and "U88888888" not in section
    assert not DutyMember.objects.exists()


def test_fallback_never_assigns_the_first_unrelated_person(calendar, monkeypatch):
    team, items = calendar
    provider = google_calendar.GoogleCalendarDutyProvider(MagicMock())
    monkeypatch.setattr(google_calendar, "build_default", lambda client: provider)
    service = MagicMock()
    page = {"items": items}
    service.events.return_value.list.return_value.execute.return_value = page
    monkeypatch.setattr(provider, "build_service", lambda: service)

    def lookup(role):
        return create_request._resolve_duty_best_effort(team, MagicMock(), "demo", role)

    assert lookup("sos") == "U33333333"
    assert lookup("default") == "U22222222"
    assert lookup("duty-1") == "U11111111"
    assert lookup("unknown") is None
    page["nextPageToken"] = "more"
    assert lookup("default") is None
    del page["nextPageToken"]
    items.append(event("sos", "U88888888"))
    assert lookup("sos") is None
    items[-1]["status"] = "cancelled"
    assert lookup("sos") == "U33333333"

    # A new explicit role must never page the organizer when a contact is missing.
    items[:] = [dict(event("Смена", "role: sos"), organizer={"email": "other@example.test"})]
    monkeypatch.setattr(provider, "_email_to_slack_user", lambda _: "U44444444")
    assert lookup("sos") is None
    # The legacy format still supports an organizer when the title matches.
    items[:] = [dict(event("sos", ""), organizer={"email": "other@example.test"})]
    assert lookup("sos") == "U44444444"


def test_role_directive_with_rich_text_and_email(calendar, monkeypatch):
    team, items = calendar
    items[:] = [event("Поддержка", '<a href="mailto:person@example.test">person@example.test</a><br>роль: editor')]
    lookup = MagicMock(return_value="U66666666")
    monkeypatch.setattr(gcal_sync, "email_to_slack_user", lookup)
    assert gcal_sync.sync_team_roster(team).outcome == "success"
    lookup.assert_called_once_with(gcal_sync.slack_client, "person@example.test")
    member = DutyRosterEntry.objects.get(team=team, role="editor").member
    assert member.slack_user_id == "U66666666" and member.display_name == member.slack_user_id
