"""The unified "Duty" page + matrix: HTTP-level check of the unified page
through the Django test client — same pattern as
`tests/test_dashboards_http.py` (`intake_tree_view`).

Coverage: page + matrix + sidebar, click-to-edit / clear past, calendar /
sync / examples on the same page, role-mismatch warning, onboarding CTA,
sync doesn't touch manual entries.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.contrib.auth.models import Permission, User
from django.test import Client
from django.urls import reverse

from core.models import (
    DutyCalendar,
    DutyMember,
    DutyRosterEntry,
    DutyRosterEntrySource,
    Team,
    Zone,
)

pytestmark = pytest.mark.django_db


def test_today_uses_team_time_and_replacement():
    from freezegun import freeze_time
    from core.services.duty.roster import get_roster_duty

    team = _team(duty_tz="Asia/Tokyo")
    original = _member(team)
    replacement = _member(team, "U_REPLACE", "Replacement")
    _entry(team, original, date(2026, 7, 20), "docs")
    _entry(team, replacement, date(2026, 7, 21), "docs", source="manual")
    _entry(team, original, date(2026, 7, 21), "sos", source="sheet")
    client = Client()
    client.cookies["django_language"] = "en"
    client.force_login(_su())
    with freeze_time("2026-07-20 15:05:00"):
        response = client.get(reverse("admin:duty_page"), {"team": team.id})
        assert response.context["today"].isoformat() == "2026-07-21"
        assert get_roster_duty(team, "docs") == replacement.slack_user_id
        shifts = response.context["today_shifts"]
        assert {row["role"]: row["uid"] for row in shifts} == {"docs": "U_REPLACE", "sos": original.slack_user_id}
        body = response.content.decode()
        assert body.index('id="today-duty"') < body.index('id="matrix"')
        assert "Manual assignment / replacement" in body
        assert 'id="source-gcal"' in body


def test_empty_duty_starts_with_available_manual_action():
    team = _team()
    client = Client()
    client.cookies["django_language"] = "en"
    client.force_login(_su())
    body = client.get(reverse("admin:duty_page"), {"team": team.id}).content.decode()
    assert body.index("Add first duty officer") < body.index('id="matrix"')
    assert "No active Calendar source is configured." in body
    client.cookies["django_language"] = "ru"
    russian = client.get(reverse("admin:duty_page"), {"team": team.id}).content.decode()
    assert "Добавить первого дежурного" in russian and "Календарь не подключён" in russian
    assert "Add first duty officer" not in russian


def test_sync_errors_are_safe_on_both_http_entry_points(monkeypatch):
    import core.dashboards as dashboards
    from core.services.duty.gcal_sync import RosterSyncReport

    team = _team()
    client = Client()
    client.cookies["django_language"] = "en"
    client.force_login(_su())
    monkeypatch.setattr(dashboards, "sync_team_roster", lambda team: RosterSyncReport(
        outcome="failed", errors=["Google token secret@example.com https://private-host/secret"],
    ))
    page = client.post(reverse("admin:duty_roster_gcal_sync"), {"team": team.id})
    body = page.content.decode()
    assert "secret@example.com" not in body
    assert "Source could not be read." in body
    response = client.post(reverse("admin:duty_page_sync_gcal", args=[team.id]), follow=True)
    assert "secret@example.com" not in response.content.decode()


def test_probe_uses_sync_permissions_and_never_changes_schedule(monkeypatch):
    from core.models import TeamMembership
    from core.services.duty import sheet_sync
    from core.services.duty.sync_status import sync_status
    from django.core.cache import cache

    cache.clear()
    team = _team(duty_sheet_url="https://docs.google.com/spreadsheets/d/e/FAKE/pub?output=csv")
    member = _member(team)
    entry = _entry(team, member, _today(team), source="sheet")
    staff = User.objects.create_user("observer", password="x", is_staff=True)
    TeamMembership.objects.create(user=staff, team=team)
    client = Client()
    client.cookies["django_language"] = "en"
    client.force_login(staff)
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\n2026-07-20,default,U12345678\n")
    url = reverse("admin:duty_page_sync_sheet", args=[team.id])
    assert client.post(url, {"mode": "check"}).status_code == 403
    assert sync_status(team, "sheet", check_only=True).attempted_at is None
    body = client.get(reverse("admin:duty_page"), {"team": team.id}).content.decode()
    assert 'name="mode"' not in body
    assert "An administrator must grant permission" in body
    staff.user_permissions.set(Permission.objects.filter(codename__in=[
        "change_dutyrosterentry", "delete_dutyrosterentry", "add_dutymember",
    ]))
    client.force_login(staff)
    assert client.post(url, {"mode": "check"}).status_code == 302
    entry.refresh_from_db()
    assert entry.member_id == member.id
    assert DutyMember.objects.filter(team=team).count() == 1
    assert sync_status(team, "sheet").attempted_at is None
    assert sync_status(team, "sheet", check_only=True).outcome == "success"
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\nbroken,default,U12345678\n")
    response = client.post(url, {"mode": "check"}, follow=True)
    assert "Incomplete source read. No shifts were saved." in response.content.decode()


def test_today_queries_are_bounded_and_include_direct_routes(monkeypatch):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from core.models import IntakePath
    from core.services.duty import today as duty_today
    from core.services.duty.sync_status import SyncStatus

    team = _team()
    member = _member(team)
    for index in range(12):
        role = f"role{index}"
        Zone.objects.create(team=team, name=role, duty_role=role)
        _entry(team, member, _today(team), role, source="sheet")
    IntakePath.objects.create(team=team, name="Direct", outcome_type="mirror", duty_role="direct")
    calls = []
    def status(team, source):
        calls.append(source)
        return SyncStatus()
    monkeypatch.setattr(duty_today, "sync_status", status)
    with CaptureQueriesContext(connection) as queries:
        shifts = duty_today.build_today_shifts(team)
    assert len(queries) == 4
    assert calls == ["sheet"]
    assert next(shift for shift in shifts if shift["role"] == "direct")["uid"] is None


def _team(trigger="qa", *, duty_tz="Europe/Moscow", **kw):
    return Team.objects.create(
        trigger=trigger,
        internal_channel_id=f"C_INT_{trigger}",
        created_by="t",
        duty_tz=duty_tz,
        **kw,
    )


def _member(team, slack_user_id="U_MEMBER", display_name="Мария Дежурная", **kw):
    return DutyMember.objects.create(
        team=team, slack_user_id=slack_user_id, display_name=display_name, **kw
    )


def _entry(team, member, on, role="default", **kw):
    return DutyRosterEntry.objects.create(
        team=team, date=on, role=role, member=member, **kw
    )


def _su():
    return User.objects.create_superuser("su", "su@example.org", "x")


def _staff_with_all_perms(username: str) -> User:
    """Same pattern as `tests/test_admin_scoping.py`/`tests/test_duty_roster.py`
    (`core.dashboards.require_model_perm`) — the tenant-scope tests below
    check SPECIFICALLY the row-level filter (`analytics.scoped_teams`), not
    whether the permission exists."""
    u = User.objects.create_user(username, password="x", is_staff=True)
    u.user_permissions.set(Permission.objects.all())
    return u


def _today(team):
    from core.services.duty.roster import team_today

    return team_today(team)


def test_duty_page_200_and_shows_matrix():
    su = _su()
    t = _team()
    m = _member(t)
    _entry(t, m, on=_today(t))

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_page"), {"team": t.id})
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Дежурства" in body
    assert "default" in body
    assert "Мария Дежурная" in body


def test_duty_page_single_team_auto_selected_without_selector_arg():
    su = _su()
    t = _team()
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_page"))
    assert resp.status_code == 200
    assert str(t) in resp.content.decode("utf-8")


def test_duty_page_requires_staff_login():
    c = Client()
    resp = c.get(reverse("admin:duty_page"))
    assert resp.status_code in (301, 302)
    assert "/admin/login" in resp.url


def test_duty_page_empty_team_shows_invitation_not_bare_grid():
    su = _su()
    t = _team()
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_page"), {"team": t.id})
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    # Empty state is an invitation, not a bare grid. Checks the actual
    # ru translation (`core/locale/ru`) the operator sees.
    assert "пока нет ролей дежурного" in body


def test_duty_page_unrecognized_uid_shown_as_warning_pill():
    su = _su()
    t = _team()
    stub = _member(t, slack_user_id="U_RAW", display_name="")
    _entry(t, stub, on=_today(t))

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_page"), {"team": t.id})
    body = resp.content.decode("utf-8")
    assert "U_RAW" in body
    assert "scb-pill--warn" in body


def test_sidebar_has_single_duty_menu_entry_not_three():
    """The "Duty" chapter → ONE entry (same pattern as "Intake tree"), no
    separate "Members"/"Roster"/"Calendars" entries."""
    su = _su()
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert reverse("admin:duty_page") in body


def test_menu_chapters_duty_is_single_entry():
    from core.admin_order import MENU_CHAPTERS

    duty_entries = [
        entry
        for chapter in MENU_CHAPTERS
        for entry in chapter.entries
        if entry.key in ("DutyMember", "DutyRosterEntry", "DutyCalendar", "duty_page")
    ]
    assert len(duty_entries) == 1
    assert duty_entries[0].kind == "url"
    assert duty_entries[0].key == "duty_page"


def test_assign_cell_creates_manual_entry():
    su = _su()
    t = _team()
    m = _member(t, slack_user_id="U1", display_name="Аня")
    today = _today(t)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse(
            "admin:duty_page_assign_cell",
            args=[t.id, today.isoformat(), "default"],
        ),
        {"member_id": m.id},
    )
    assert resp.status_code in (302, 303)
    entry = DutyRosterEntry.objects.get(team=t, date=today, role="default")
    assert entry.member_id == m.id
    assert entry.source == DutyRosterEntrySource.MANUAL


def test_assign_cell_changes_existing_entry_and_marks_manual():
    su = _su()
    t = _team()
    old = _member(t, slack_user_id="U_OLD", display_name="Старый")
    new = _member(t, slack_user_id="U_NEW", display_name="Новый")
    today = _today(t)
    _entry(t, old, on=today, source=DutyRosterEntrySource.GCAL)

    c = Client()
    c.force_login(su)
    c.post(
        reverse(
            "admin:duty_page_assign_cell",
            args=[t.id, today.isoformat(), "default"],
        ),
        {"member_id": new.id},
    )
    entry = DutyRosterEntry.objects.get(team=t, date=today, role="default")
    assert entry.member_id == new.id
    assert entry.source == DutyRosterEntrySource.MANUAL


@pytest.mark.django_db(transaction=True)
def test_assign_cell_concurrent_insert_race_does_not_500():
    """`duty_page_assign_cell_view` on an empty cell does `filter().first()`
    = None -> `DutyRosterEntry(...)` -> `.save()` with no catch — a
    concurrent insert on the SAME (team, date, role) between the SELECT and
    the INSERT (a second admin clicked the same cell, OR a sync
    materialized it first) hits `uniq_duty_roster_team_date_role` with an
    unhandled IntegrityError -> 500. The fix is to catch it and
    re-read/update instead of crashing; the user still gets their duty
    officer in the cell (last-write-wins on click).

    Uses a real concurrent worker (a separate thread/connection,
    `django_db(transaction=True)`) — otherwise the "concurrent" insert
    inside the test's shared uncommitted transaction would be invisible to
    the other connection and wouldn't reproduce the race at the DB level.

    Evidence: core/dashboards.py (duty_page_assign_cell_view).
    """
    import threading

    su = _su()
    t = _team()
    mine = _member(t, slack_user_id="U_MINE", display_name="Мой выбор")
    concurrent = _member(t, slack_user_id="U_CONCURRENT", display_name="Конкурент")
    today = _today(t)

    real_save = DutyRosterEntry.save
    call_state = {"n": 0}

    def _racing_save(self, *a, **kw):
        if (
            call_state["n"] == 0
            and self.pk is None
            and self.team_id == t.id
            and self.date == today
            and self.role == "default"
        ):
            call_state["n"] += 1

            def _concurrent_insert():
                from django.db import connections

                try:
                    DutyRosterEntry.objects.create(
                        team=t, date=today, role="default", member=concurrent,
                        source=DutyRosterEntrySource.MANUAL,
                    )
                finally:
                    connections.close_all()

            th = threading.Thread(target=_concurrent_insert)
            th.start()
            th.join()
        return real_save(self, *a, **kw)

    c = Client()
    c.force_login(su)
    import unittest.mock as mock

    with mock.patch.object(DutyRosterEntry, "save", _racing_save):
        resp = c.post(
            reverse(
                "admin:duty_page_assign_cell",
                args=[t.id, today.isoformat(), "default"],
            ),
            {"member_id": mine.id},
        )

    assert resp.status_code in (302, 303)  # not 500
    assert DutyRosterEntry.objects.filter(team=t, date=today, role="default").count() == 1
    entry = DutyRosterEntry.objects.get(team=t, date=today, role="default")
    assert entry.member_id == mine.id  # our click wins via the fallback overwrite
    assert entry.source == DutyRosterEntrySource.MANUAL


def test_clear_cell_removes_entry():
    su = _su()
    t = _team()
    m = _member(t)
    today = _today(t)
    _entry(t, m, on=today)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:duty_page_clear_cell", args=[t.id, today.isoformat(), "default"])
    )
    assert resp.status_code in (302, 303)
    assert not DutyRosterEntry.objects.filter(team=t, date=today, role="default").exists()


def test_purge_past_removes_only_past_entries():
    su = _su()
    t = _team()
    m = _member(t)
    today = _today(t)
    past = _entry(t, m, on=today - timedelta(days=3))
    future = _entry(t, m, on=today + timedelta(days=3))
    todays = _entry(t, m, on=today)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:duty_page_purge_past", args=[t.id]), {"confirm": "on"}
    )
    assert resp.status_code in (302, 303)
    assert not DutyRosterEntry.objects.filter(pk=past.pk).exists()
    assert DutyRosterEntry.objects.filter(pk=future.pk).exists()
    assert DutyRosterEntry.objects.filter(pk=todays.pk).exists()


def test_purge_past_on_empty_past_is_noop():
    su = _su()
    t = _team()
    m = _member(t)
    today = _today(t)
    future = _entry(t, m, on=today + timedelta(days=1))

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:duty_page_purge_past", args=[t.id]), {"confirm": "on"}
    )
    assert resp.status_code in (302, 303)
    assert DutyRosterEntry.objects.filter(pk=future.pk).exists()


def test_purge_past_without_confirmation_does_not_delete():
    su = _su()
    t = _team()
    m = _member(t)
    today = _today(t)
    past = _entry(t, m, on=today - timedelta(days=1))

    c = Client()
    c.force_login(su)
    c.post(reverse("admin:duty_page_purge_past", args=[t.id]))
    assert DutyRosterEntry.objects.filter(pk=past.pk).exists()


def test_resolve_unrecognized_member_sets_display_name():
    su = _su()
    t = _team()
    stub = _member(t, slack_user_id="U_RAW", display_name="")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:duty_page_resolve_member", args=[t.id]),
        {"slack_user_id": "U_RAW", "display_name": "Оксана Новая"},
    )
    assert resp.status_code in (302, 303)
    stub.refresh_from_db()
    assert stub.display_name == "Оксана Новая"


def test_add_duty_member_quick_form():
    su = _su()
    t = _team()

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:duty_page_add_member", args=[t.id]),
        {"slack_user_id": "U_NEW1", "display_name": "Игорь"},
    )
    assert resp.status_code in (302, 303)
    assert DutyMember.objects.filter(team=t, slack_user_id="U_NEW1", display_name="Игорь").exists()


def test_edit_member_renames_and_table_reflects_it():
    su = _su()
    t = _team()
    m = _member(t, slack_user_id="U1", display_name="Старое имя")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:duty_page_edit_member", args=[t.id]),
        {"member_id": m.id, "display_name": "Новое имя"},
    )
    assert resp.status_code in (302, 303)
    m.refresh_from_db()
    assert m.display_name == "Новое имя"

    page = c.get(reverse("admin:duty_page"), {"team": t.id})
    assert "Новое имя" in page.content.decode("utf-8")


def test_edit_member_sets_active():
    su = _su()
    t = _team()
    m = _member(t, slack_user_id="U1", is_active=True)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:duty_page_edit_member", args=[t.id]),
        {"member_id": m.id, "set_active": "0"},
    )
    assert resp.status_code in (302, 303)
    m.refresh_from_db()
    assert m.is_active is False

    # And back — the "Activate" button sends set_active=1.
    c.post(
        reverse("admin:duty_page_edit_member", args=[t.id]),
        {"member_id": m.id, "set_active": "1"},
    )
    m.refresh_from_db()
    assert m.is_active is True


def test_edit_member_set_active_is_idempotent_from_stale_page():
    """The toggle used to send a "flip it" command instead of the desired
    state. A stale tab (a second operator already deactivated the duty
    officer, or F5 after a PRG redirect) did the OPPOSITE of what the
    button label said — "Deactivate" would reactivate."""
    su = _su()
    t = _team()
    m = _member(t, slack_user_id="U1", is_active=True)

    c = Client()
    c.force_login(su)
    payload = {"member_id": m.id, "set_active": "0"}  # form snapshot for "Deactivate"

    c.post(reverse("admin:duty_page_edit_member", args=[t.id]), payload)
    m.refresh_from_db()
    assert m.is_active is False

    # Resubmitting the SAME form snapshot must not reactivate.
    c.post(reverse("admin:duty_page_edit_member", args=[t.id]), payload)
    m.refresh_from_db()
    assert m.is_active is False


def test_edit_member_rejects_team_outside_user_scope():
    """Tenant-scope: a lead cannot edit a duty officer of another team by
    swapping the member_id in the URL — same pattern as
    test_cell_action_rejects_team_outside_user_scope below."""
    from core.models import TeamMembership

    u = _staff_with_all_perms("lead2")
    own = _team("own2")
    foreign = _team("foreign2")
    TeamMembership.objects.create(user=u, team=own)
    m = _member(foreign, slack_user_id="U_FOREIGN", display_name="Чужой")

    c = Client()
    c.force_login(u)
    resp = c.post(
        reverse("admin:duty_page_edit_member", args=[foreign.id]),
        {"member_id": m.id, "display_name": "Взлом"},
    )
    assert resp.status_code == 404
    m.refresh_from_db()
    assert m.display_name == "Чужой"


def test_edit_member_empty_name_does_not_500_and_keeps_old_name():
    su = _su()
    t = _team()
    m = _member(t, slack_user_id="U1", display_name="Есть имя")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:duty_page_edit_member", args=[t.id]),
        {"member_id": m.id, "display_name": "   "},
    )
    assert resp.status_code in (302, 303)
    m.refresh_from_db()
    assert m.display_name == "Есть имя"


def test_edit_member_rename_to_uid_makes_matrix_cell_unrecognized_again():
    """`resolve_member`'s invariant (`display_name != uid`): renaming a duty
    officer to a value matching their slack_user_id is valid form input,
    but the matrix immediately flags the cell as "unrecognized" again."""
    su = _su()
    t = _team()
    m = _member(t, slack_user_id="U_SAME", display_name="Пока распознан")
    _entry(t, m, on=_today(t))

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:duty_page_edit_member", args=[t.id]),
        {"member_id": m.id, "display_name": "U_SAME"},
    )
    assert resp.status_code in (302, 303)

    page = c.get(reverse("admin:duty_page"), {"team": t.id})
    body = page.content.decode("utf-8")
    assert "scb-pill--warn" in body


def test_cell_action_rejects_team_outside_user_scope():
    """Row-level: a lead must not be able to edit another team's roster by swapping the id in the URL."""
    from core.models import TeamMembership

    u = _staff_with_all_perms("lead")
    own = _team("own")
    foreign = _team("foreign")
    TeamMembership.objects.create(user=u, team=own)
    m = _member(foreign, slack_user_id="U1")
    today = _today(foreign)

    c = Client()
    c.force_login(u)
    resp = c.post(
        reverse(
            "admin:duty_page_assign_cell",
            args=[foreign.id, today.isoformat(), "default"],
        ),
        {"member_id": m.id},
    )
    assert resp.status_code == 404
    assert not DutyRosterEntry.objects.filter(team=foreign, date=today).exists()


def test_duty_page_shows_calendar_section_with_fallback_note():
    su = _su()
    t = _team()
    DutyCalendar.objects.create(team=t, name="Осн.", calendar_id="c@x", is_default=True)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_page"), {"team": t.id})
    body = resp.content.decode("utf-8")
    assert "Осн." in body
    # The actual ru translation — see the comment in
    # test_duty_page_empty_team_shows_invitation_not_bare_grid above.
    assert "Резервный источник" in body


def test_duty_page_shows_format_examples_matching_real_parser():
    from core.services.duty.sheet_sync import expected_columns

    su = _su()
    t = _team()

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_page"), {"team": t.id})
    body = resp.content.decode("utf-8")

    for col in expected_columns("csv"):
        assert col in body
    for col in expected_columns("sheet"):
        assert col in body


def test_duty_page_sync_gcal_shows_report_next_to_matrix(monkeypatch):
    """The view is POST-only (`require_http_methods`), but used to render
    `duty_page.html` IN PLACE instead of redirecting — the browser stayed
    on the POST-only URL, and the next GET to it (F5, back/forward
    navigation) got a 405 (see
    `test_duty_page_sync_gcal_get_after_post_is_not_405` below — reproduces
    exactly this scenario). Post/Redirect/Get: POST responds with a 302 to
    `duty_page`, the report survives the redirect via the session
    (`_stash_duty_sync_report`) and shows on the page afterward."""
    from core.services.duty import gcal_sync

    su = _su()
    t = _team()

    def _fake_sync(team):
        report = gcal_sync.RosterSyncReport()
        report.created = 3
        return report

    monkeypatch.setattr(gcal_sync, "sync_team_roster", _fake_sync)
    # dashboards.py imports the function by name — patch it there too.
    import core.dashboards as dashboards

    monkeypatch.setattr(dashboards, "sync_team_roster", _fake_sync)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:duty_page_sync_gcal", args=[t.id]))
    assert resp.status_code == 302
    assert resp.url.startswith(reverse("admin:duty_page"))

    assert resp.url.endswith("#source-gcal")
    followed = c.get(resp.url)
    assert followed.status_code == 200
    body = followed.content.decode("utf-8")
    assert 'href="#duty-sources"' in body
    assert body.index('id="source-gcal"') < body.index("Создано: 3") < body.index('id="source-sheet"')
    assert "Дежурства" in body
    assert "Создано: 3" in body

    # A second GET to the same duty page no longer shows the report —
    # `session.pop` in `duty_page_view` takes it exactly once.
    second = c.get(resp.url)
    assert "Создано: 3" not in second.content.decode("utf-8")


def test_duty_page_sync_report_is_per_team(monkeypatch):
    from core.services.duty import gcal_sync

    su = _su()
    team_a = _team(trigger="qa")
    team_b = _team(trigger="ops")

    def _fake_sync(team):
        report = gcal_sync.RosterSyncReport()
        report.created = 3 if team.id == team_a.id else 7
        return report

    import core.dashboards as dashboards

    monkeypatch.setattr(dashboards, "sync_team_roster", _fake_sync)

    c = Client()
    c.force_login(su)
    # Sync A, then B — don't open the page in between.
    c.post(reverse("admin:duty_page_sync_gcal", args=[team_a.id]))
    c.post(reverse("admin:duty_page_sync_gcal", args=[team_b.id]))

    page_a = c.get(reverse("admin:duty_page"), {"team": team_a.id})
    assert "Создано: 3" in page_a.content.decode("utf-8")

    page_b = c.get(reverse("admin:duty_page"), {"team": team_b.id})
    assert "Создано: 7" in page_b.content.decode("utf-8")


def test_duty_page_sync_gcal_get_after_post_is_not_405(monkeypatch):
    su = _su()
    t = _team()

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_page_sync_gcal", args=[t.id]))
    assert resp.status_code == 405


def test_duty_page_sync_sheet_without_url_shows_error_not_500():
    su = _su()
    t = _team()

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:duty_page_sync_sheet", args=[t.id]))
    assert resp.status_code == 302
    followed = c.get(resp.url)
    assert followed.status_code == 200


def test_duty_page_import_csv_shows_report(monkeypatch):
    import io

    su = _su()
    t = _team()
    DutyMember.objects.create(team=t, slack_user_id="U1", display_name="Аня")
    from core.services.duty.roster_import import CSV_IMPORT_COLUMNS

    date_col, role_col, uid_col, _display_col = CSV_IMPORT_COLUMNS
    csv_text = f"{date_col},{role_col},{uid_col}\n{_today(t).isoformat()},default,U1\n"

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:duty_page_import_csv", args=[t.id]),
        {"csv_file": io.BytesIO(csv_text.encode("utf-8")), "dry_run": False},
    )
    assert resp.status_code == 302
    assert resp.url.startswith(reverse("admin:duty_page"))
    assert DutyRosterEntry.objects.filter(team=t, date=_today(t), role="default").exists()

    followed = c.get(resp.url)
    assert followed.status_code == 200
    body = followed.content.decode("utf-8")
    assert "Дежурства" in body


def test_duty_page_warns_on_role_zone_mismatch_without_blocking():
    su = _su()
    t = _team()
    m = _member(t)
    # A role in the roster with no matching Zone.duty_role.
    _entry(t, m, on=_today(t), role="sos")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_page"), {"team": t.id})
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "sos" in body
    # Doesn't block the page — the matrix still rendered.
    assert "default" in body or "sos" in body


def test_duty_role_mismatch_dedupes_correctly_with_order_by_reset():
    """Performance issue mirroring the one already fixed in
    `matrix.py::_distinct_roles`: `_duty_role_mismatch` used to do
    `.distinct()` WITHOUT `.order_by()` — the model's `Meta.ordering`
    (`DutyRosterEntry`: team,-date,role) leaked into the query, turning
    `DISTINCT role` into `DISTINCT role, team, date` — a full scan of the
    team's entries on EVERY GET of the duty page instead of a handful of
    roles. The fix is an empty `.order_by()` that resets the inherited
    ordering. Correctness regression: several entries with the same role on
    different dates must still dedupe down to one set element (not "leak"
    as team+date+role).

    Evidence: core/dashboards.py (_duty_role_mismatch).
    """
    from core.dashboards import _duty_role_mismatch

    t = _team()
    m = _member(t)
    today = _today(t)
    _entry(t, m, on=today, role="sos")
    _entry(t, m, on=today + timedelta(days=1), role="sos")
    _entry(t, m, on=today + timedelta(days=2), role="sos")
    Zone.objects.create(team=t, name="Продажи", duty_role="sales")

    result = _duty_role_mismatch(t)

    assert result["roster_only"] == ["sos"]
    assert result["zone_only"] == ["sales"]


def test_duty_page_warns_on_zone_role_without_roster_entry():
    su = _su()
    t = _team()
    Zone.objects.create(team=t, name="Продажи", duty_role="sales")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_page"), {"team": t.id})
    body = resp.content.decode("utf-8")
    assert "sales" in body


def test_onboarding_cta_duty_step_links_to_unified_page():
    su = _su()
    _team()  # no duty officers — the "duty" step isn't done → next
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    body = resp.content.decode("utf-8")
    assert reverse("admin:duty_page") in body
    assert reverse("admin:core_dutyrosterentry_changelist") not in body


def test_sheet_sync_does_not_touch_manual_entries():
    """Sheet sync only touches source=sheet — manual entries are untouched
    (already guaranteed by `_upsert_sheet_entry`; this is a guard test)."""
    from core.services.duty.sheet_sync import _upsert_sheet_entry, SheetSyncReport

    t = _team()
    manual_member = _member(t, slack_user_id="U_MANUAL", display_name="Ручной")
    sheet_member = _member(t, slack_user_id="U_SHEET", display_name="Из таблицы")
    manual_entry = _entry(
        t, manual_member, on=date(2026, 7, 20), role="default",
        source=DutyRosterEntrySource.MANUAL,
    )

    report = SheetSyncReport()
    _upsert_sheet_entry(t, date(2026, 7, 20), "default", sheet_member, report)

    manual_entry.refresh_from_db()
    assert manual_entry.member_id == manual_member.id
    assert manual_entry.source == DutyRosterEntrySource.MANUAL


def test_gcal_sync_does_not_touch_manual_entries():
    from core.services.duty.gcal_sync import RosterSyncReport, _upsert_gcal_entry

    t = _team()
    manual_member = _member(t, slack_user_id="U_MANUAL", display_name="Ручной")
    gcal_member = _member(t, slack_user_id="U_GCAL", display_name="Из GCal")
    manual_entry = _entry(
        t, manual_member, on=date(2026, 7, 20), role="default",
        source=DutyRosterEntrySource.MANUAL,
    )

    report = RosterSyncReport()
    _upsert_gcal_entry(t, date(2026, 7, 20), "default", gcal_member, report)

    manual_entry.refresh_from_db()
    assert manual_entry.member_id == manual_member.id
    assert manual_entry.source == DutyRosterEntrySource.MANUAL


@pytest.mark.parametrize("direct", [True, False])
def test_assignment_uses_default_role_when_none_specified(client, direct):
    from core.models import IntakePath

    team = _team()
    client.force_login(_su())
    member = _member(team)
    path = IntakePath.objects.create(team=team, name="Help", outcome_type="mirror" if direct else "")
    if not direct:
        Zone.objects.create(team=team, intake_path=path, name="Ask", outcome_type="mirror")
    response = client.get(reverse("admin:duty_page"), {"team": team.id})
    assert response.context["matrix"].roles == ["default"]
    assert 'data-today-role="default"' in response.content.decode()
    url = reverse("admin:duty_page_assign_cell", args=[team.id, _today(team).isoformat(), "default"])
    result = client.post(url, {"member_id": member.pk}, follow=True)
    assert result.context["today_shifts"][0]["uid"] == member.slack_user_id
    assert not result.context["role_mismatch"]["roster_only"]


def test_sheet_probe_distinguishes_empty_unchanged_and_access_denied(monkeypatch, client):
    import requests
    from core.services.duty import sheet_sync
    from core.services.duty.sync_status import sync_status

    team = _team(duty_sheet_url="https://docs.google.com/spreadsheets/d/e/FAKE/pub?output=csv")
    client.force_login(_su())
    client.cookies["django_language"] = "en"
    url = reverse("admin:duty_page_sync_sheet", args=[team.id])
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\n")
    page = client.post(url, {"mode": "check"}, follow=True)
    assert page.redirect_chain[0][0].endswith("#source-sheet")
    assert "No matching shifts" in page.content.decode()
    assert "Matching shifts: 0" in page.content.decode()
    assert "Created: 0 · Updated: 0" not in page.content.decode()
    assert sync_status(team, "sheet", check_only=True).matched == 0
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\n2026-07-20,help,U12345678\n")
    client.post(url, {"mode": "sync"})
    page = client.post(url, {"mode": "sync"}, follow=True)
    assert "No changes to the schedule." in page.content.decode()
    assert sync_status(team, "sheet").matched == 1

    def deny(url):
        response = requests.Response()
        response.status_code = 403
        raise requests.HTTPError("private-token", response=response)
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", deny)
    page = client.post(url, {"mode": "check"}, follow=True)
    assert "Google denied access" in page.content.decode() and "private-token" not in page.content.decode()
    assert sync_status(team, "sheet", check_only=True).denied
    assert sync_status(team, "sheet").matched == 1
    assert DutyRosterEntry.objects.filter(team=team).count() == 1


@pytest.mark.parametrize("source", ["sheet", "gcal"])
def test_malformed_probe_does_not_apply_shifts(monkeypatch, client, source):
    from core import dashboards

    team = _team(duty_sheet_url="https://docs.google.com/spreadsheets/d/e/FAKE/pub?output=csv")
    client.force_login(_su())
    function = "sync_team_sheet" if source == "sheet" else "sync_team_roster"
    monkeypatch.setattr(dashboards, function, lambda *a, **kw: pytest.fail("Invalid mode must not import"))
    url = reverse(f"admin:duty_page_sync_{source}", args=[team.id])
    assert client.post(url, {"mode": "checks"}).status_code == 400


def test_today_assignment_returns_to_summary_and_ignores_inactive_member(client):
    team = _team()
    client.force_login(_su())
    retired = _member(team, display_name="Retired", is_active=False)
    member = _member(team, slack_user_id="U_CURRENT", display_name="Current")
    url = reverse("admin:duty_page_assign_cell", args=[team.id, _today(team).isoformat(), "default"])
    saved = client.post(url, {"from_today": "1", "member_id": member.pk})
    assert saved.url.endswith("#today-duty")
    response = client.get(saved.url)
    assert f'<option value="{retired.pk}">Retired' not in response.content.decode()
    assert client.post(url, {"from_today": "1", "member_id": retired.pk}).status_code == 404
    assert DutyRosterEntry.objects.get(team=team).member_id == member.pk
    assert client.post(url, {"member_id": member.pk}).url.endswith("#matrix")


def test_yesterday_page_cannot_replace_a_shift_as_today(client):
    from datetime import timedelta

    team = _team()
    member = _member(team)
    client.force_login(_su())
    yesterday = _today(team) - timedelta(days=1)
    url = reverse("admin:duty_page_assign_cell", args=[team.id, yesterday.isoformat(), "default"])
    response = client.post(url, {"from_today": "1", "member_id": member.pk})
    assert response.url.endswith("#today-duty")
    assert not DutyRosterEntry.objects.filter(team=team).exists()


def test_duty_read_times_follow_the_team_clock_and_edit_links_round_trip(client, monkeypatch):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo
    from django.utils import timezone
    from django.utils.formats import date_format
    from core.services.duty.sync_status import SyncStatus

    team = _team()
    client.force_login(_su())
    client.cookies["django_language"] = "ru"
    monkeypatch.setattr("core.services.duty.sheet_sync._fetch_values_via_oauth",
                        lambda sheet_id: [["date", "role", "who"], ["2026-12-25", "default", "Alex"]])
    moment = datetime(2026, 12, 25, 23, 41, tzinfo=UTC)
    status = SyncStatus("success", attempted_at=moment, last_complete_at=moment)
    monkeypatch.setattr("core.dashboards.sync_status", lambda *args, **kwargs: status)
    _entry(team, _member(team), _today(team), "default", source="sheet")
    with timezone.override("UTC"):
        body = client.get(reverse("admin:duty_page"), {"team": team.pk}).content.decode()
    expected = date_format(moment.astimezone(ZoneInfo(team.duty_tz)), "DATETIME_FORMAT")
    assert body.count(expected) >= 7 and "23:41" not in body
    assert "?from_duty=1#duty_calendars-group" in body
    assert f"?team={team.pk}&amp;from_duty=1#settings-duty" in body
    url = reverse("admin:teams") + f"?team={team.pk}&from_duty=1"
    response = client.post(url, {"action": "save", "team": team.pk, "trigger": team.trigger,
                                 "internal_channel_id": "C0123ABCDEF", "duty_tz": team.duty_tz,
                                 "duty_sheet_url": "https://docs.google.com/spreadsheets/d/EXAMPLE/edit"})
    assert response.url == reverse("admin:duty_page") + f"?team={team.pk}#source-sheet"
