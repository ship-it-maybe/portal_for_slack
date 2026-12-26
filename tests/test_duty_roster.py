"""Per-team duty roster contracts across models, resolution, CSV, and admin.

Duty resolution prefers the roster, falls back to Google Calendar, and finally
returns no duty member while preserving best-effort behavior.
"""

from __future__ import annotations

import io
from datetime import date
from unittest.mock import MagicMock

import pytest
from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.test import Client
from django.urls import reverse
from freezegun import freeze_time

from bolt.handlers import create_request
from core.models import DutyMember, DutyRosterEntry, RequestUrgency, Team, TeamMembership
from core.services.duty.roster import get_roster_duty
from core.services.duty.roster_import import import_roster_csv

pytestmark = pytest.mark.django_db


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


def _entry(team, member, on=None, role="default"):
    return DutyRosterEntry.objects.create(
        team=team, date=on or date(2026, 7, 11), role=role, member=member
    )


def test_duty_member_unique_per_team_slack_id():
    t = _team()
    _member(t, slack_user_id="U1")
    with pytest.raises(IntegrityError):
        DutyMember.objects.create(team=t, slack_user_id="U1", display_name="Дубль")


def test_duty_member_same_slack_id_allowed_across_teams():
    t1, t2 = _team("a"), _team("b")
    _member(t1, slack_user_id="U1")
    # The same Slack ID is valid because uniqueness is scoped by team.
    _member(t2, slack_user_id="U1")


def test_duty_roster_entry_unique_per_team_date_role():
    t = _team()
    m = _member(t)
    _entry(t, m)
    with pytest.raises(IntegrityError):
        DutyRosterEntry.objects.create(team=t, date=date(2026, 7, 11), role="default", member=m)


def test_duty_roster_entry_different_role_same_day_allowed():
    t = _team()
    m = _member(t)
    _entry(t, m, role="default")
    # A different role on the same day is a distinct roster slot.
    DutyRosterEntry.objects.create(team=t, date=date(2026, 7, 11), role="sos", member=m)


def test_duty_roster_entry_clean_rejects_cross_team_member():
    t1, t2 = _team("a"), _team("b")
    foreign_member = _member(t2)
    entry = DutyRosterEntry(team=t1, date=date(2026, 7, 11), role="default", member=foreign_member)
    with pytest.raises(ValidationError):
        entry.clean()


def test_duty_member_slack_user_id_verbose_name_is_translatable():
    from django.utils.functional import Promise

    field = DutyMember._meta.get_field("slack_user_id")
    assert isinstance(field.verbose_name, Promise)
    assert str(field.verbose_name) == "Slack ID"


def test_roster_hit_for_team_date_role():
    t = _team()
    m = _member(t)
    _entry(t, m, on=date(2026, 7, 11), role="default")
    with freeze_time("2026-07-11 08:00:00"):
        assert get_roster_duty(t) == m.slack_user_id


def test_roster_no_entry_returns_none():
    t = _team()
    assert get_roster_duty(t) is None


def test_roster_different_role_not_matched():
    t = _team()
    m = _member(t)
    _entry(t, m, on=date(2026, 7, 11), role="sos")
    with freeze_time("2026-07-11 08:00:00"):
        assert get_roster_duty(t, role="default") is None
        assert get_roster_duty(t, role="sos") == m.slack_user_id


def test_roster_ignores_inactive_member():
    t = _team()
    m = _member(t, is_active=False)
    _entry(t, m, on=date(2026, 7, 11))
    with freeze_time("2026-07-11 08:00:00"):
        assert get_roster_duty(t) is None


def test_roster_resolves_date_in_team_tz_not_utc():
    """Resolve by the team's local date rather than the current UTC date.

    At 22:30 UTC on July 10, Europe/Moscow is already on July 11, so the July 11
    roster entry must be selected.
    """
    t = _team(duty_tz="Europe/Moscow")
    m = _member(t)
    _entry(t, m, on=date(2026, 7, 11))
    with freeze_time("2026-07-10 22:30:00"):
        assert get_roster_duty(t) == m.slack_user_id


def test_roster_invalid_duty_tz_falls_back_to_utc_not_raise():
    t = _team(duty_tz="Not/ATimezone")
    m = _member(t)
    _entry(t, m, on=date(2026, 7, 11))
    with freeze_time("2026-07-11 08:00:00"):
        # An invalid timezone degrades to resolution by UTC date.
        assert get_roster_duty(t) == m.slack_user_id


def test_resolve_duty_best_effort_prefers_roster_over_gcal(monkeypatch):
    t = _team()
    m = _member(t)
    _entry(t, m, on=date(2026, 7, 11))

    def _boom_if_called(*a, **k):
        raise AssertionError("GCal не должен вызываться при roster-хите")

    monkeypatch.setattr(
        "core.services.duty.google_calendar.build_default", _boom_if_called
    )
    with freeze_time("2026-07-11 08:00:00"):
        assert create_request._resolve_duty_best_effort(t, MagicMock(), "cal") == m.slack_user_id


def test_resolve_duty_best_effort_falls_back_to_gcal_when_no_roster(monkeypatch):
    t = _team()

    class _Provider:
        def get_current_duty(self, *a, **k):
            return "U_FROM_GCAL"

    monkeypatch.setattr(
        "core.services.duty.google_calendar.build_default", lambda c: _Provider()
    )
    assert create_request._resolve_duty_best_effort(t, MagicMock(), "cal") == "U_FROM_GCAL"


def test_resolve_duty_best_effort_swallows_roster_lookup_exception(monkeypatch):
    """A failing roster query remains fail-open and falls back to Calendar."""
    t = _team()

    def _raise(*a, **k):
        raise RuntimeError("roster query exploded")

    monkeypatch.setattr(create_request, "get_roster_duty", _raise)

    class _Provider:
        def get_current_duty(self, *a, **k):
            return "U_FROM_GCAL"

    monkeypatch.setattr(
        "core.services.duty.google_calendar.build_default", lambda c: _Provider()
    )
    assert create_request._resolve_duty_best_effort(t, MagicMock(), "cal") == "U_FROM_GCAL"


def test_resolve_duty_best_effort_none_when_neither_source_has_duty(monkeypatch):
    """Return None when neither an empty roster nor the provider yields a duty."""
    t = _team()

    class _Raising:
        def get_current_duty(self, *a, **k):
            raise RuntimeError("provider exploded")

    monkeypatch.setattr(
        "core.services.duty.google_calendar.build_default", lambda c: _Raising()
    )
    assert create_request._resolve_duty_best_effort(t, MagicMock(), "cal") is None


@pytest.mark.django_db(transaction=True)
def test_process_create_snapshots_roster_duty_in_request(monkeypatch):
    """Use a committed transaction because duty resolution runs in another thread.

    `_process_create` gives its executor thread a separate database connection,
    which cannot see the main thread's uncommitted test transaction. This test
    intentionally exercises the real resolver, so the roster entry must be
    committed and visible across connections.
    """
    from core.models import Request

    t = _team()
    m = _member(t, slack_user_id="U_ROSTER_DUTY", display_name="Пётр Дежурный")
    _entry(t, m, on=date(2026, 7, 11))

    monkeypatch.setattr(
        create_request, "fetch_user_display_name", lambda *a, **k: m.display_name
    )

    class _Prof:
        name = "Автор"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "500.5"}
    payload = {
        "channel": "C_SRC", "thread_ts": "10.0", "invocation_ts": "10.1",
        "author": "U_AUTH", "team_id": t.id,
    }

    with freeze_time("2026-07-11 08:00:00"):
        create_request._process_create(client, t, payload, None, RequestUrgency.NORMAL, "вопрос")

    req = Request.objects.get(team=t)
    assert req.duty_user_id == "U_ROSTER_DUTY"
    assert req.duty_user_name == "Пётр Дежурный"


def _csv(text: str) -> io.BytesIO:
    return io.BytesIO(text.encode("utf-8"))


def test_import_creates_new_entries_by_slack_user_id():
    t = _team()
    _member(t, slack_user_id="U1", display_name="Аня")
    csv_text = "date,role,slack_user_id\n2026-07-11,default,U1\n"

    report = import_roster_csv(t, _csv(csv_text), dry_run=False)

    assert report.created == 1
    assert report.updated == 0
    assert report.errors == []
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member.slack_user_id == "U1"


def test_import_resolves_by_display_name_when_no_slack_user_id():
    t = _team()
    _member(t, slack_user_id="U1", display_name="Аня")
    csv_text = "date,role,display_name\n2026-07-11,default,Аня\n"

    report = import_roster_csv(t, _csv(csv_text), dry_run=False)

    assert report.created == 1
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member.display_name == "Аня"


def test_import_default_role_when_blank():
    t = _team()
    _member(t, slack_user_id="U1")
    csv_text = "date,role,slack_user_id\n2026-07-11,,U1\n"

    report = import_roster_csv(t, _csv(csv_text), dry_run=False)

    assert report.created == 1
    assert DutyRosterEntry.objects.filter(team=t, role="default").exists()


def test_import_updates_existing_entry():
    t = _team()
    old = _member(t, slack_user_id="U_OLD", display_name="Старый")
    new = _member(t, slack_user_id="U_NEW", display_name="Новый")
    _entry(t, old, on=date(2026, 7, 11))
    csv_text = "date,role,slack_user_id\n2026-07-11,default,U_NEW\n"

    report = import_roster_csv(t, _csv(csv_text), dry_run=False)

    assert report.created == 0
    assert report.updated == 1
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member_id == new.id


def test_import_dry_run_does_not_persist():
    t = _team()
    _member(t, slack_user_id="U1")
    csv_text = "date,role,slack_user_id\n2026-07-11,default,U1\n"

    report = import_roster_csv(t, _csv(csv_text), dry_run=True)

    assert report.dry_run is True
    assert report.created == 1
    assert DutyRosterEntry.objects.count() == 0


def test_import_display_name_collision_reports_row_error_not_first():
    """Reject ambiguous display names instead of choosing an arbitrary member.

    The row must report an explicit error and create no roster entry.
    """
    t = _team()
    _member(t, slack_user_id="U1", display_name="Аня")
    _member(t, slack_user_id="U2", display_name="Аня")
    csv_text = "date,role,display_name\n2026-07-11,default,Аня\n"

    report = import_roster_csv(t, _csv(csv_text), dry_run=False)

    assert report.created == 0
    assert len(report.errors) == 1
    assert "slack_user_id" in report.errors[0].message
    assert DutyRosterEntry.objects.count() == 0


def test_import_display_name_no_collision_across_teams():
    """The same display name in different teams is not ambiguous."""
    t1, t2 = _team("a"), _team("b")
    _member(t1, slack_user_id="U1", display_name="Аня")
    _member(t2, slack_user_id="U2", display_name="Аня")
    csv_text = "date,role,display_name\n2026-07-11,default,Аня\n"

    report = import_roster_csv(t1, _csv(csv_text), dry_run=False)

    assert report.created == 1
    assert len(report.errors) == 0
    entry = DutyRosterEntry.objects.get(team=t1, date=date(2026, 7, 11))
    assert entry.member.slack_user_id == "U1"


def test_import_reports_error_for_unknown_member():
    t = _team()
    csv_text = "date,role,slack_user_id\n2026-07-11,default,U_GHOST\n"

    report = import_roster_csv(t, _csv(csv_text), dry_run=False)

    assert report.created == 0
    assert len(report.errors) == 1
    assert report.errors[0].line == 2
    assert DutyRosterEntry.objects.count() == 0


def test_import_reports_error_for_bad_date():
    t = _team()
    _member(t, slack_user_id="U1")
    csv_text = "date,role,slack_user_id\nnot-a-date,default,U1\n"

    report = import_roster_csv(t, _csv(csv_text), dry_run=False)

    assert report.created == 0
    assert len(report.errors) == 1


def test_import_row_without_member_hint_is_error():
    t = _team()
    csv_text = "date,role,slack_user_id\n2026-07-11,default,\n"

    report = import_roster_csv(t, _csv(csv_text), dry_run=False)

    assert len(report.errors) == 1
    assert report.created == 0


def test_import_partial_batch_valid_rows_still_apply():
    """A malformed row must not prevent valid rows from being imported."""
    t = _team()
    _member(t, slack_user_id="U1")
    csv_text = (
        "date,role,slack_user_id\n"
        "2026-07-11,default,U1\n"
        "bad-date,default,U1\n"
        "2026-07-12,default,U_GHOST\n"
    )

    report = import_roster_csv(t, _csv(csv_text), dry_run=False)

    assert report.created == 1
    assert len(report.errors) == 2
    assert DutyRosterEntry.objects.count() == 1


def _staff_with_all_perms(username: str) -> User:
    """Grant model permissions so tests reach the row-level team scope.

    Django otherwise rejects staff at `ModelAdmin.has_view_permission` before
    the scoped queryset is evaluated.
    """
    u = User.objects.create_user(username, password="x", is_staff=True)
    u.user_permissions.set(Permission.objects.all())
    return u


def test_duty_member_admin_scoped_to_own_team():
    u = _staff_with_all_perms("lead")
    t1 = _team("a")
    t2 = _team("b")
    TeamMembership.objects.create(user=u, team=t1)
    _member(t1, slack_user_id="U_OWN")
    _member(t2, slack_user_id="U_FOREIGN")

    c = Client()
    c.force_login(u)
    resp = c.get(reverse("admin:core_dutymember_changelist"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "U_OWN" in body
    assert "U_FOREIGN" not in body


def test_duty_roster_entry_admin_scoped_to_own_team():
    u = _staff_with_all_perms("lead")
    t1, t2 = _team("a"), _team("b")
    TeamMembership.objects.create(user=u, team=t1)
    # Empty display names make the member column expose Slack IDs, which lets the
    # assertion distinguish rows. Long markers avoid accidental substrings in
    # the CSRF token that would make a negative body assertion flaky.
    m1 = _member(t1, slack_user_id="U_ROSTER_OWN", display_name="")
    m2 = _member(t2, slack_user_id="U_ROSTER_FOREIGN", display_name="")
    _entry(t1, m1, on=date(2026, 7, 11))
    _entry(t2, m2, on=date(2026, 7, 11))

    c = Client()
    c.force_login(u)
    resp = c.get(reverse("admin:core_dutyrosterentry_changelist"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "U_ROSTER_OWN" in body
    assert "U_ROSTER_FOREIGN" not in body


def test_duty_roster_import_view_requires_login():
    c = Client()
    resp = c.get(reverse("admin:duty_roster_import"))
    assert resp.status_code in (302, 403)


def test_duty_roster_import_view_get_200():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_roster_import"))
    assert resp.status_code == 200


def test_duty_roster_import_view_post_creates_entry_and_shows_report():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team()
    _member(t, slack_user_id="U1", display_name="Аня")

    c = Client()
    c.force_login(su)
    csv_file = SimpleUploadedFile(
        "roster.csv",
        b"date,role,slack_user_id\n2026-07-11,default,U1\n",
        content_type="text/csv",
    )
    resp = c.post(
        reverse("admin:duty_roster_import"),
        {"team": t.id, "csv_file": csv_file, "dry_run": ""},
    )
    assert resp.status_code == 200
    assert DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 11)).exists()
    body = resp.content.decode("utf-8")
    assert "Создано: 1" in body


def test_duty_roster_import_view_team_field_scoped_for_lead():
    """A team lead's import form must not offer teams they do not manage.

    Grant all model permissions so this test isolates the row-level filter.
    """
    u = _staff_with_all_perms("lead")
    t1 = _team("a")
    _team("b")  # must not appear in the lead's form choices
    TeamMembership.objects.create(user=u, team=t1)

    c = Client()
    c.force_login(u)
    resp = c.get(reverse("admin:duty_roster_import"))
    assert resp.status_code == 200
    form = resp.context["form"]
    team_ids = set(form.fields["team"].queryset.values_list("id", flat=True))
    assert team_ids == {t1.id}
