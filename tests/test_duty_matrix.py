"""Unified "Duty" page + matrix: cruft removal (`DutyCalendar.sort_order`),
resolving a "person" from a roster entry, and a clean matrix data builder
(roles × dates) for the future unified page (a follow-up pass — this covers
only the model/services).

Evidence: core/models.py (DutyCalendar), core/services/duty/resolve.py
(resolve_member), core/services/duty/matrix.py (build_month_matrix).
"""

from __future__ import annotations

from datetime import date

import pytest
from django.contrib.auth.models import User
from django.urls import reverse

from core.models import DutyCalendar, DutyMember, DutyRosterEntry, IntakePath, Team, Zone
from core.services.duty.matrix import build_month_matrix
from core.services.duty.resolve import resolve_member
from core.services.duty.roster import team_today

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


def _entry(team, member, on=None, role="default", **kw):
    return DutyRosterEntry.objects.create(
        team=team, date=on or date(2026, 7, 11), role=role, member=member, **kw
    )


def test_duty_calendar_has_no_sort_order_field():
    assert not any(f.name == "sort_order" for f in DutyCalendar._meta.get_fields())


def test_resolve_member_known_duty_member_is_recognized():
    t = _team()
    m = _member(t, slack_user_id="U1", display_name="Аня")
    entry = _entry(t, m)

    resolved = resolve_member(entry)

    assert resolved.recognized is True
    assert resolved.display == "Аня"
    assert resolved.uid == "U1"


def test_resolve_member_raw_uid_stub_without_display_name_is_unrecognized():
    """The sheet sync auto-creates `DutyMember(display_name="")` when the
    Slack ID resolves but there's no human name (`sheet_sync._resolve_who`).
    Such an entry is an "unrecognized UID": highlight it in the matrix."""
    t = _team()
    stub = _member(t, slack_user_id="U_RAW", display_name="")
    entry = _entry(t, stub)

    resolved = resolve_member(entry)

    assert resolved.recognized is False
    assert resolved.display is None


def test_resolve_member_gcal_uid_stub_display_name_equals_uid_is_unrecognized():
    """The gcal sync (`gcal_sync._resolve_or_create_member`) defaults
    `display_name` to the `slack_uid` ITSELF when there's no human name
    (unlike the sheet stub's `display_name=""`). A single "empty" check
    isn't enough — `display_name == slack_user_id` is also an "unrecognized
    UID", otherwise the matrix won't highlight it and the operator won't
    realize the name doesn't resolve."""
    t = _team()
    stub = _member(t, slack_user_id="U_RAW", display_name="U_RAW")
    entry = _entry(t, stub)

    resolved = resolve_member(entry)

    assert resolved.recognized is False
    assert resolved.display is None
    assert resolved.uid == "U_RAW"
    assert resolved.uid == "U_RAW"


def test_matrix_columns_are_distinct_roles_from_roster_zones_and_direct_paths():
    t = _team()
    m = _member(t)
    _entry(t, m, on=date(2026, 7, 11), role="default")
    _entry(t, m, on=date(2026, 7, 12), role="sos")
    Zone.objects.create(team=t, name="Продажи", duty_role="sales")
    IntakePath.objects.create(team=t, name="Direct", outcome_type="duty_ping", duty_role="operations")
    IntakePath.objects.create(team=t, name="Duplicate", outcome_type="mirror", duty_role="sales")
    other = _team("other")
    IntakePath.objects.create(team=other, name="Other", outcome_type="duty_ping", duty_role="foreign")

    matrix = build_month_matrix(t, today=date(2026, 7, 11))

    assert matrix.roles == ["default", "operations", "sales", "sos"]


def test_direct_duty_ping_first_assignment_is_available_without_zone_or_roster(client):
    team = _team()
    IntakePath.objects.create(team=team, name="Urgent", outcome_type="duty_ping", duty_role="sos")
    member = _member(team)
    user = User.objects.create_superuser("operator", "operator@example.com", "test")
    client.force_login(user)
    today = team_today(team)
    assert not team.zones.exists()
    assert not DutyRosterEntry.objects.filter(team=team).exists()

    response = client.get(reverse("admin:duty_page"), {"team": team.pk})
    assert response.status_code == 200
    assert response.context["matrix"].roles == ["sos"]
    assert response.context["matrix"].rows[0].cells["sos"].display is None
    assign_url = reverse("admin:duty_page_assign_cell", args=[team.pk, today.isoformat(), "sos"])
    assert f'action="{assign_url}"' in response.content.decode()

    response = client.post(assign_url, {"member_id": member.pk})
    assert response.status_code == 302
    entry = DutyRosterEntry.objects.get(team=team, date=today, role="sos")
    assert entry.member == member
    assert entry.source == "manual"
    assert build_month_matrix(team, today).rows[0].cells["sos"].display == member.display_name


def test_matrix_rows_span_one_month_window_from_today():
    t = _team()
    matrix = build_month_matrix(t, today=date(2026, 7, 11))

    dates = [row.date for row in matrix.rows]
    assert dates[0] == date(2026, 7, 11)
    assert dates[-1] == date(2026, 8, 10)
    assert date(2026, 7, 10) not in dates  # yesterday — not in the window (forward only)


def test_matrix_cell_has_display_for_assigned_role():
    t = _team()
    m = _member(t, slack_user_id="U1", display_name="Аня")
    _entry(t, m, on=date(2026, 7, 11), role="default")

    matrix = build_month_matrix(t, today=date(2026, 7, 11))

    row = next(r for r in matrix.rows if r.date == date(2026, 7, 11))
    assert row.cells["default"].display == "Аня"
    assert row.cells["default"].recognized is True


def test_matrix_cell_is_none_when_role_unfilled_on_date():
    t = _team()
    m = _member(t)
    _entry(t, m, on=date(2026, 7, 11), role="default")
    _entry(t, m, on=date(2026, 7, 12), role="sos")

    matrix = build_month_matrix(t, today=date(2026, 7, 11))

    row = next(r for r in matrix.rows if r.date == date(2026, 7, 11))
    assert row.cells["sos"].display is None
    assert row.cells["sos"].recognized is True  # an empty cell is not "unrecognized"


def test_matrix_is_today_and_is_weekend_flags():
    t = _team()
    matrix = build_month_matrix(t, today=date(2026, 7, 11))  # Saturday

    today_row = next(r for r in matrix.rows if r.date == date(2026, 7, 11))
    assert today_row.is_today is True
    assert today_row.is_weekend is True  # 2026-07-11 is a Saturday

    monday_row = next(r for r in matrix.rows if r.date == date(2026, 7, 13))
    assert monday_row.is_today is False
    assert monday_row.is_weekend is False


def test_matrix_flags_unrecognized_uid_cell():
    t = _team()
    stub = _member(t, slack_user_id="U_RAW", display_name="")
    _entry(t, stub, on=date(2026, 7, 11), role="default")

    matrix = build_month_matrix(t, today=date(2026, 7, 11))

    row = next(r for r in matrix.rows if r.date == date(2026, 7, 11))
    assert row.cells["default"].recognized is False
    assert row.cells["default"].uid == "U_RAW"


def test_matrix_empty_team_has_no_roles_and_all_cells_none():
    t = _team()
    matrix = build_month_matrix(t, today=date(2026, 7, 11))

    assert matrix.roles == []
    assert all(row.cells == {} for row in matrix.rows)
