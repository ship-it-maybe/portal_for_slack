"""A shared role follows event times. Only the first person owns the request."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.urls import reverse
from freezegun import freeze_time

from bolt.blocks import internal_post
from bolt.handlers import create_request
from core.models import DutyCalendar, DutyMember, DutyRosterEntry, IntakePath, Request, Team
from core.services.duty import gcal_sync, google_calendar
from core.services.duty.shifts import shift_recipients
from core.services.duty.today import build_today_shifts

pytestmark = pytest.mark.django_db


def event(uid, start=None, end=None, title="Дежурство"):
    return {
        "summary": title,
        "description": uid,
        "start": {"dateTime": f"2026-12-28T{start}:00+03:00"} if start else {"date": "2026-12-28"},
        "end": {"dateTime": f"2026-12-28T{end}:00+03:00"} if end else {"date": "2026-12-29"},
    }


@pytest.fixture
def desk(monkeypatch):
    team = Team.objects.create(
        trigger="desk", internal_channel_id="CTEAM", created_by="test", duty_tz="Europe/Istanbul",
    )
    cal = DutyCalendar.objects.create(
        team=team, calendar_id="demo", name="Desk", is_default=True, shared_role="default",
    )
    events = [
        event("U33333333", "12:00", "23:00", "Duty 3"),
        event("U22222222", "08:00", "17:00"),
        event("U11111111", title="Desk coverage 08–17"),
        event("U33333333", "13:00", "14:00"),
        dict(event("U99999999"), status="cancelled"),
    ]
    monkeypatch.setattr(google_calendar.GoogleCalendarDutyProvider, "build_service", lambda self: object())
    monkeypatch.setattr(gcal_sync, "_fetch_events", lambda *args: events)
    with freeze_time("2026-12-28 10:00:00") as clock:
        yield team, cal, events, clock


@pytest.mark.parametrize("resolution", [False, True])
@pytest.mark.parametrize("single", [False, True])
def test_request_mentions_each_active_person_once_and_keeps_one_owner(desk, monkeypatch, resolution, single):
    team, cal, events, clock = desk
    team.resolution_workflow = resolution
    team.save()
    assert not gcal_sync.sync_team_roster(team).errors
    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *args: SimpleNamespace(name="Q", department=""))
    monkeypatch.setattr(create_request, "fetch_user_display_name", lambda *args: "On call")
    monkeypatch.setattr(create_request, "sync_internal_card_reactions", MagicMock())
    client = MagicMock()
    client.chat_postMessage.return_value = {"ok": True, "ts": "300.1"}
    payload = dict(team_id=team.id, destination=team.internal_channel_id,
                   channel="CTEAM" if single else "CSOURCE", thread_ts="100.0", invocation_ts="100.0",
                   author="U00000001", prompt_ts="102.1", tail="Hi", question_addition="Hi")
    create_request._process_create(client, team, payload, None, "normal", "" if resolution else "Hi")
    req = Request.objects.get()
    assert req.owner_id == req.duty_user_id == "U11111111"
    assert req.assignee_user_id == ("U11111111" if resolution else "")
    assert req.additional_duty_user_ids == ["U22222222", "U33333333"]
    posts = [call.kwargs for call in client.chat_postMessage.call_args_list if "<@U" in str(call.kwargs)]
    assert len(posts) == 1 and posts[0]["channel"] == "CTEAM"
    assert str(posts[0]).count("<@U") == 3
    for uid in ["U11111111", "U22222222", "U33333333"]:
        assert str(posts[0]).count(f"<@{uid}>") == 1
    assert "<@U" not in str(internal_post.build(req))
    if resolution:
        from core.services.resolution import Conflict, link_solution

        assert "U22222222" not in str(internal_post.build_source_status(req))
        with pytest.raises(Conflict, match="assignee|ответствен|исполнител"):
            link_solution(req, "U22222222", str(req.created_at.timestamp() + 60), "U22222222")
    else:
        assert posts[0]["thread_ts"] == req.team_thread_ts


def test_import_checks_actual_times_deduplicates_and_preserves_overrides(desk):
    team, cal, events, clock = desk

    def ids():
        return [m.slack_user_id for m in shift_recipients(cal, "default")]

    preview = gcal_sync.sync_team_roster(team, check_only=True)
    assert not preview.errors and preview.matched == 4
    assert not cal.shifts.exists() and not team.duty_members.exists()
    report = gcal_sync.sync_team_roster(team)
    assert report.changes == preview.changes and report.created == 4
    assert not DutyRosterEntry.objects.exists()
    assert ids() == ["U11111111", "U22222222", "U33333333"]
    assert not shift_recipients(cal, "other")
    events.reverse()
    assert not gcal_sync.sync_team_roster(team).changes
    assert build_today_shifts(team)[0]["display"] == "U11111111, U22222222, U33333333"
    clock.move_to("2026-12-28 08:59:59")
    assert ids() == ["U11111111", "U22222222"]
    clock.move_to("2026-12-28 09:00:00")
    assert ids() == ["U11111111", "U22222222", "U33333333"]
    clock.move_to("2026-12-28 14:00:00")
    assert ids() == ["U11111111", "U33333333"]
    manual = DutyMember.objects.create(team=team, slack_user_id="U00000009")
    override = DutyRosterEntry.objects.create(team=team, date=date(2026, 12, 28), role="default", member=manual)
    assert ids() == ["U00000009"]
    assert not gcal_sync.sync_team_roster(team).changes and ids() == ["U00000009"]
    override.delete()
    assert ids() == ["U11111111", "U33333333"]
    clock.move_to("2026-12-28 21:00:00")
    assert ids() == []


def test_sync_error_or_empty_read_keeps_old_intervals(desk):
    team, cal, events, clock = desk
    assert gcal_sync.sync_team_roster(team).created == 4
    events[:] = [event("U99999999"), event("", "09:00", "12:00")]
    assert gcal_sync.sync_team_roster(team).errors
    assert not team.duty_members.filter(slack_user_id="U99999999").exists()
    events[:] = [event("U99999999", "13:00", "09:00")]
    assert gcal_sync.sync_team_roster(team).errors
    events.clear()
    assert gcal_sync.sync_team_roster(team).errors and cal.shifts.count() == 4
    assert gcal_sync.sync_team_roster(team, allow_empty=True).deleted == 4
    assert not cal.shifts.exists()


def test_remove_manual_override_without_a_display_name(desk, client, django_user_model):
    team, cal, events, clock = desk
    assert not gcal_sync.sync_team_roster(team).errors
    client.force_login(django_user_model.objects.create_superuser("root", "", "unused"))
    args = [team.pk, "2026-12-28", "default"]
    member = team.duty_members.get(slack_user_id="U22222222")
    response = client.post(reverse("admin:duty_page_assign_cell", args=args),
                           {"member_id": member.pk, "from_today": "1"}, follow=True)
    clear = reverse("admin:duty_page_clear_cell", args=args)
    assert clear in response.content.decode().split('id="today-duty"')[1].split("</section>")[0]
    assert clear in response.content.decode().split('id="matrix"')[1]
    assert shift_recipients(cal, "default") == [member]
    # A stale browser tab cannot remove a newer replacement.
    client.post(clear, {"from_today": "1", "member_id": member.pk + 1})
    assert shift_recipients(cal, "default") == [member]
    response = client.post(clear, {"from_today": "1", "member_id": member.pk}, follow=True)
    assert response.context["today_shifts"][0]["display"] == "U11111111, U22222222, U33333333"
    assert cal.shifts.count() == 4


def test_only_selected_role_calendar_and_active_team_members_are_mentioned(desk, monkeypatch):
    from core.dashboards import _build_wizard_preview
    from core.services.team_integrity import duty_configuration

    team, cal, events, clock = desk
    other = DutyCalendar.objects.create(team=team, calendar_id="second", name="Second", shared_role="editor")
    monkeypatch.setattr(gcal_sync, "_fetch_events",
                        lambda service, key, *args: events if key == "demo" else [event("U44444444")])
    assert not gcal_sync.sync_team_roster(team).errors
    path = IntakePath.objects.create(
        team=team, name="Help", duty_calendar=other, outcome_type="duty_ping", duty_role="editor",
    )
    assert create_request._resolve_duty_mention(team, path) == "<@U44444444>"
    assert duty_configuration(team, [path])["roster_today"]
    path.duty_role = "default"
    path.save()
    assert not create_request._resolve_duty_mention(team, path)
    assert duty_configuration(team, [path])["missing_roster"]
    path.duty_calendar = None
    path.save()
    team.duty_members.filter(slack_user_id="U22222222").update(is_active=False)
    recipient = create_request._resolve_duty_mention(team, path)
    assert recipient == "<@U11111111> <@U33333333>"
    assert recipient in str(_build_wizard_preview(team)["wizard_paths"])
    client = MagicMock()
    client.chat_postMessage.return_value = {"ok": True, "ts": "7.1"}
    monkeypatch.setattr(create_request, "fetch_user_display_name", lambda *args: "")
    monkeypatch.setattr(create_request, "_replace_prompt", MagicMock())
    payload = {"author": "U00000001", "channel": "CIN", "thread_ts": "6.2", "invocation_ts": "6.2"}
    for _ in range(2):
        create_request._send_instant_outcome(client, team, payload, path, None)
    client.chat_postMessage.assert_called_once()
    notification = client.chat_postMessage.call_args.kwargs["text"]
    assert notification.count(recipient) == 1 and notification.count("<@U") == 2


def test_mixed_calendar_errors_and_source_change_do_not_publish_old_shifts(desk, monkeypatch):
    team, cal, events, clock = desk
    assert gcal_sync.sync_team_roster(team).created == 4
    events[:] = [event("U44444444\nроль: editor")]
    assert gcal_sync.sync_team_roster(team).errors and cal.shifts.count() == 4
    events[:] = [event("U44444444")]

    def change_role(*args):
        cal.shared_role = "editor"
        cal.save(update_fields=["shared_role"])
        return events

    monkeypatch.setattr(gcal_sync, "_fetch_events", change_role)
    assert gcal_sync.sync_team_roster(team).errors
    assert not cal.shifts.exists()
    assert not shift_recipients(cal, "editor")
    assert not team.duty_members.filter(slack_user_id="U44444444").exists()


def test_equal_start_order_and_night_shift(desk):
    team, cal, events, clock = desk
    events[:] = [event("U33333333"), event("U11111111"), {
        "summary": "Night shift", "description": "U22222222",
        "start": {"dateTime": "2026-12-28T23:00:00+03:00"},
        "end": {"dateTime": "2026-12-29T01:00:00+03:00"},
    }]
    assert gcal_sync.sync_team_roster(team).created == 3
    clock.move_to("2026-12-28 20:59:59")
    assert [m.slack_user_id for m in shift_recipients(cal, "default")] == ["U11111111", "U33333333", "U22222222"]
    clock.move_to("2026-12-28 21:00:00")
    assert [m.slack_user_id for m in shift_recipients(cal, "default")] == ["U22222222"]
    clock.move_to("2026-12-28 22:00:00")
    assert not shift_recipients(cal, "default")


def test_shared_shifts_do_not_mask_an_empty_daily_calendar(desk, monkeypatch):
    team, cal, events, _ = desk
    DutyCalendar.objects.create(team=team, calendar_id="daily", name="Daily")
    member = DutyMember.objects.create(team=team, slack_user_id="U55555555")
    entry = DutyRosterEntry.objects.create(
        team=team, date=date(2026, 12, 28), role="editor", source="gcal", member=member,
    )
    monkeypatch.setattr(gcal_sync, "_fetch_events", lambda _, key, *args: events if key == "demo" else [])
    report = gcal_sync.sync_team_roster(team)
    assert report.errors and not cal.shifts.exists()
    entry.refresh_from_db()
    confirmed = gcal_sync.sync_team_roster(team, allow_empty=True)
    assert not confirmed.errors and cal.shifts.count() == 4
    assert not DutyRosterEntry.objects.filter(pk=entry.pk).exists()
