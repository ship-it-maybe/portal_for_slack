from __future__ import annotations

import inspect
from datetime import date

import pytest
from django.contrib.auth.models import Group, Permission, User
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from core import dashboards
from core.models import (
    DutyMember,
    DutyRosterEntry,
    IntakePath,
    IntakeTemplate,
    Team,
    TeamMembership,
    Zone,
)

pytestmark = pytest.mark.django_db


def _team(trigger="perm"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_{trigger}", created_by="t"
    )


def _grant(user: User, *codenames: str) -> None:
    """Grants the user Django permissions by codename (the `app_label.codename`
    format isn't required — `Permission.codename` has no app prefix)."""
    bare = [c.split(".", 1)[1] if "." in c else c for c in codenames]
    perms = list(Permission.objects.filter(codename__in=bare))
    assert len(perms) == len(bare), f"permission(s) not found: {bare}"
    user.user_permissions.add(*perms)


EXEMPT = {
    # Read-only (GET), mutate nothing.
    "team_load_view",
    "member_load_view",
    "form_preview_view",
    "intake_tree_view",
    "intake_tree_confirm_deactivate_path_view",
    "intake_schema_import_example_view",
    "duty_page_view",
    # A live Slack API call (auth.test/conversations.info), not a model
    # mutation — team-scoped via analytics.scoped_teams.
    "connectivity_check_view",
    # Already check request.user.is_superuser explicitly in the body (the
    # whole config of all teams at once — analytics.scoped_teams doesn't
    # make sense here).
    "config_export_view",
    "config_import_view",
}


def test_every_mutating_dashboard_view_checks_model_permission():
    all_views = {
        name: fn
        for name, fn in inspect.getmembers(dashboards, inspect.isfunction)
        if fn.__module__ == "core.dashboards" and name.endswith("_view")
    }
    assert len(all_views) > 30, "The admin stub could not find the dashboard views."

    missing = [
        name
        for name, fn in all_views.items()
        if name not in EXEMPT and not getattr(fn, "_requires_model_perm", None)
    ]
    assert not missing, f"Write handlers missing permission checks {sorted(missing)}"


def test_staff_without_permission_gets_403_on_intake_tree_add_path():
    lead = User.objects.create_user("lead_noperm", password="x", is_staff=True)
    team = _team()
    TeamMembership.objects.create(user=lead, team=team)

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_add_path"),
        {"team": team.id, "name": "Новый тип", "description": ""},
    )
    assert resp.status_code == 403
    assert not IntakePath.objects.filter(team=team, name="Новый тип").exists()


def test_staff_with_permission_can_add_intake_path():
    lead = User.objects.create_user("lead_withperm", password="x", is_staff=True)
    team = _team()
    TeamMembership.objects.create(user=lead, team=team)
    _grant(lead, "core.add_intakepath")

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_add_path"),
        {"team": team.id, "name": "Новый тип", "description": ""},
    )
    assert resp.status_code == 302
    assert IntakePath.objects.filter(team=team, name="Новый тип").exists()


def test_staff_without_permission_gets_403_on_zone_toggle():
    lead = User.objects.create_user("lead_noperm2", password="x", is_staff=True)
    team = _team("perm2")
    TeamMembership.objects.create(user=lead, team=team)
    zone = Zone.objects.create(team=team, name="Домен", is_active=True)

    c = Client()
    c.force_login(lead)
    resp = c.post(reverse("admin:intake_tree_toggle_zone", args=[zone.pk]))
    assert resp.status_code == 403
    zone.refresh_from_db()
    assert zone.is_active is True  # untouched


def test_staff_with_permission_can_toggle_zone():
    lead = User.objects.create_user("lead_withperm2", password="x", is_staff=True)
    team = _team("perm3")
    TeamMembership.objects.create(user=lead, team=team)
    _grant(lead, "core.change_zone")
    zone = Zone.objects.create(team=team, name="Домен", is_active=True)

    c = Client()
    c.force_login(lead)
    resp = c.post(reverse("admin:intake_tree_toggle_zone", args=[zone.pk]))
    assert resp.status_code == 302
    zone.refresh_from_db()
    assert zone.is_active is False


def _lead_user(username: str, team: Team) -> User:
    """A user in the stock "Team lead" group (ensure_default_groups)."""
    call_command("ensure_default_groups")
    lead_group = Group.objects.get(name="Team lead")
    user = User.objects.create_user(username, password="x", is_staff=True)
    user.groups.add(lead_group)
    TeamMembership.objects.create(user=user, team=team)
    return user


def test_lead_group_can_clear_duty_cell():
    team = _team("h4clear")
    lead = _lead_user("lead_h4clear", team)
    member = DutyMember.objects.create(team=team, slack_user_id="U1", display_name="A")
    entry = DutyRosterEntry.objects.create(
        team=team, date=date(2026, 1, 5), role="default", member=member
    )

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:duty_page_clear_cell", args=[team.id, "2026-01-05", "default"])
    )
    assert resp.status_code == 302
    assert not DutyRosterEntry.objects.filter(pk=entry.pk).exists()


def test_restricted_user_without_delete_gets_403_on_clear_cell():
    """The permission is real (delete_dutyrosterentry is the only one
    granted), but without it — 403, as before. Confirms the fix didn't make
    the view accessible to EVERYONE."""
    team = _team("h4clear2")
    user = User.objects.create_user("restricted_h4clear", password="x", is_staff=True)
    TeamMembership.objects.create(user=user, team=team)
    _grant(user, "core.change_dutyrosterentry")  # NOT delete
    member = DutyMember.objects.create(team=team, slack_user_id="U1", display_name="A")
    entry = DutyRosterEntry.objects.create(
        team=team, date=date(2026, 1, 5), role="default", member=member
    )

    c = Client()
    c.force_login(user)
    resp = c.post(
        reverse("admin:duty_page_clear_cell", args=[team.id, "2026-01-05", "default"])
    )
    assert resp.status_code == 403
    assert DutyRosterEntry.objects.filter(pk=entry.pk).exists()


def test_lead_group_can_purge_past_shifts():
    team = _team("h4purge")
    lead = _lead_user("lead_h4purge", team)

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:duty_page_purge_past", args=[team.id]), {"confirm": "on"}
    )
    assert resp.status_code == 302


@pytest.mark.parametrize(
    "url_name,args_fn",
    [
        ("admin:duty_page_sync_gcal", lambda team: [team.id]),
        ("admin:duty_page_sync_sheet", lambda team: [team.id]),
        ("admin:duty_roster_gcal_sync", lambda team: []),
        ("admin:duty_roster_sheet_sync", lambda team: []),
    ],
)
def test_restricted_user_without_delete_or_add_cannot_sync(url_name, args_fn):
    """A single change_dutyrosterentry used to let a user reach a sync that
    deletes shifts (delete_dutyrosterentry) and creates duty officers
    (add_dutymember) — a user blocked from those could still wipe out a
    range."""
    team = _team(f"h4sync_{url_name.split(':')[-1][-4:]}")
    user = User.objects.create_user(
        f"restricted_{url_name.split(':')[-1]}", password="x", is_staff=True
    )
    TeamMembership.objects.create(user=user, team=team)
    _grant(user, "core.change_dutyrosterentry")  # NOT delete, NOT add_dutymember

    c = Client()
    c.force_login(user)
    kwargs = {"team": team.id} if not args_fn(team) else {}
    resp = c.post(reverse(url_name, args=args_fn(team)), kwargs)
    assert resp.status_code == 403


@pytest.mark.parametrize(
    "url_name,args_fn",
    [
        ("admin:duty_page_sync_gcal", lambda team: [team.id]),
        ("admin:duty_page_sync_sheet", lambda team: [team.id]),
        ("admin:duty_roster_gcal_sync", lambda team: []),
        ("admin:duty_roster_sheet_sync", lambda team: []),
    ],
)
def test_lead_group_can_reach_sync_views(url_name, args_fn):
    """A legitimate lead isn't blocked by the new, broader permission set."""
    team = _team(f"h4ok_{url_name.split(':')[-1][-4:]}")
    lead = _lead_user(f"lead_{url_name.split(':')[-1]}", team)

    c = Client()
    c.force_login(lead)
    kwargs = {"team": team.id} if not args_fn(team) else {}
    resp = c.post(reverse(url_name, args=args_fn(team)), kwargs)
    assert resp.status_code != 403


def test_restricted_user_without_add_gets_403_on_intake_schema_import():
    """change_intakepath+change_zone used to let a user reach the import,
    which on a new team mostly CREATES paths/zones (add_*)."""
    team = _team("h4import")
    user = User.objects.create_user("restricted_h4import", password="x", is_staff=True)
    TeamMembership.objects.create(user=user, team=team)
    _grant(user, "core.change_intakepath", "core.change_zone")  # NOT add_*

    c = Client()
    c.force_login(user)
    resp = c.get(reverse("admin:intake_schema_import"))
    assert resp.status_code == 403


def test_lead_group_can_reach_intake_schema_import():
    team = _team("h4importok")
    lead = _lead_user("lead_h4import", team)

    c = Client()
    c.force_login(lead)
    resp = c.get(reverse("admin:intake_schema_import"))
    assert resp.status_code == 200


def test_restricted_user_without_add_intaketemplate_gets_403_on_add_zone_with_new_template():
    team = _team("h1t4a")
    path = IntakePath.objects.create(team=team, name="Тип")
    user = User.objects.create_user("restricted_h1t4a", password="x", is_staff=True)
    TeamMembership.objects.create(user=user, team=team)
    _grant(user, "core.add_zone")  # NOT add_intaketemplate

    c = Client()
    c.force_login(user)
    resp = c.post(
        reverse("admin:intake_tree_add_zone", args=[path.pk]),
        {
            "name": "Домен",
            "outcome_type": "suggest",
            "new_template_text": "See {channel_link}",
        },
    )
    assert resp.status_code == 403
    assert not Zone.objects.filter(team=team, name="Домен").exists()
    assert not IntakeTemplate.objects.filter(team=team).exists()


def test_lead_group_can_add_zone_with_new_template():
    team = _team("h1t4aok")
    path = IntakePath.objects.create(team=team, name="Тип")
    lead = _lead_user("lead_h1t4a", team)

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_add_zone", args=[path.pk]),
        {
            "name": "Домен",
            "outcome_type": "suggest",
            "new_template_text": "See {channel_link}",
        },
    )
    assert resp.status_code == 302
    zone = Zone.objects.get(team=team, name="Домен")
    assert zone.template is not None
    assert zone.template.text == "See {channel_link}"


def test_restricted_user_without_add_intaketemplate_gets_403_on_edit_zone_outcome():
    team = _team("h1t4b")
    zone = Zone.objects.create(team=team, name="Домен")
    user = User.objects.create_user("restricted_h1t4b", password="x", is_staff=True)
    TeamMembership.objects.create(user=user, team=team)
    _grant(user, "core.change_zone")  # NOT add_intaketemplate

    c = Client()
    c.force_login(user)
    resp = c.post(
        reverse("admin:intake_tree_edit_zone_outcome", args=[zone.pk]),
        {"outcome_type": "suggest", "new_template_text": "See {channel_link}"},
    )
    assert resp.status_code == 403
    zone.refresh_from_db()
    assert zone.template_id is None
    assert not IntakeTemplate.objects.filter(team=team).exists()


def test_restricted_user_without_add_intaketemplate_gets_403_on_edit_path_outcome():
    team = _team("h1t4c")
    path = IntakePath.objects.create(team=team, name="Тип")
    user = User.objects.create_user("restricted_h1t4c", password="x", is_staff=True)
    TeamMembership.objects.create(user=user, team=team)
    _grant(user, "core.change_intakepath")  # NOT add_intaketemplate

    c = Client()
    c.force_login(user)
    resp = c.post(
        reverse("admin:intake_tree_edit_path_outcome", args=[path.pk]),
        {"outcome_type": "suggest", "new_template_text": "See {channel_link}"},
    )
    assert resp.status_code == 403
    path.refresh_from_db()
    assert path.template_id is None
    assert not IntakeTemplate.objects.filter(team=team).exists()


def test_zone_outcome_form_refuses_new_template_without_user_permission():
    """A regression guard on the architectural gap itself: `Zone.clean()`
    (`outcome_problems`) requires an ALREADY-SAVED `template_id` for the
    SUGGEST outcome at the point of `ModelForm._post_clean()` — meaning the
    `IntakeTemplate` save itself cannot be moved out of `Form.clean()`
    without breaking cross-validation (see the `_ZoneOutcomeFormBase`
    docstring). Instead, `clean()` MUST know whether the user has
    `add_intaketemplate` and refuse (without writing to the DB) if not —
    which is exactly what this test checks: without a `user`/without the
    permission, `is_valid()` returns False and not a single row hits the
    DB, while the `@require_model_perm(..., "core.add_intaketemplate")`
    decorator on the view itself is an already-independent, earlier line
    of defense (checked by the HTTP tests above)."""
    from django.contrib.auth.models import User as _User

    from core.dashboards import ZoneOutcomeEditForm

    team = _team("h1t4clean")
    zone = Zone.objects.create(team=team, name="Домен")
    no_perm_user = _User.objects.create_user("no_perm_h1t4clean", password="x", is_staff=True)

    form = ZoneOutcomeEditForm(
        {"outcome_type": "suggest", "new_template_text": "See {channel_link}"},
        instance=zone,
        team=team,
        user=no_perm_user,
    )
    assert form.is_valid() is False
    assert IntakeTemplate.objects.filter(team=team).count() == 0

    # No `user=` at all — also refused (safe default), not a silent pass.
    form_no_user = ZoneOutcomeEditForm(
        {"outcome_type": "suggest", "new_template_text": "See {channel_link}"},
        instance=zone,
        team=team,
    )
    assert form_no_user.is_valid() is False
    assert IntakeTemplate.objects.filter(team=team).count() == 0


def test_zone_outcome_form_creates_template_when_user_has_permission():
    """The positive side of the same guard: a user WITH the permission —
    `is_valid()` passes and creates EXACTLY ONE `IntakeTemplate`."""
    from django.contrib.auth.models import User as _User

    from core.dashboards import ZoneOutcomeEditForm

    team = _team("h1t4cleanok")
    zone = Zone.objects.create(team=team, name="Домен")
    perm_user = _User.objects.create_user("perm_h1t4clean", password="x", is_staff=True)
    _grant(perm_user, "core.add_intaketemplate")

    form = ZoneOutcomeEditForm(
        {"outcome_type": "suggest", "new_template_text": "See {channel_link}"},
        instance=zone,
        team=team,
        user=perm_user,
    )
    assert form.is_valid(), form.errors
    assert IntakeTemplate.objects.filter(team=team).count() == 1


def test_restricted_user_without_add_gets_403_on_duty_roster_csv_import():
    """A single change_dutyrosterentry used to let a user reach the CSV
    import, which creates NEW entries on unoccupied (date, role) pairs —
    the same class of gap as the one in intake_schema_import_view."""
    team = _team("h1t4d")
    user = User.objects.create_user("restricted_h1t4d", password="x", is_staff=True)
    TeamMembership.objects.create(user=user, team=team)
    _grant(user, "core.change_dutyrosterentry")  # NOT add_dutyrosterentry

    c = Client()
    c.force_login(user)
    resp = c.get(reverse("admin:duty_roster_import"))
    assert resp.status_code == 403


def test_lead_group_can_reach_duty_roster_csv_import():
    team = _team("h1t4dok")
    lead = _lead_user("lead_h1t4d", team)

    c = Client()
    c.force_login(lead)
    resp = c.get(reverse("admin:duty_roster_import"))
    assert resp.status_code == 200


def test_restricted_user_without_add_gets_403_on_assign_empty_duty_cell():
    """An empty matrix cell is an INSERT, not an UPDATE; a single
    change_dutyrosterentry must not let it through."""
    team = _team("h1t4e")
    user = User.objects.create_user("restricted_h1t4e", password="x", is_staff=True)
    TeamMembership.objects.create(user=user, team=team)
    _grant(user, "core.change_dutyrosterentry")  # NOT add_dutyrosterentry
    member = DutyMember.objects.create(team=team, slack_user_id="U1", display_name="A")

    c = Client()
    c.force_login(user)
    resp = c.post(
        reverse("admin:duty_page_assign_cell", args=[team.id, "2026-02-02", "default"]),
        {"member_id": member.id},
    )
    assert resp.status_code == 403
    assert not DutyRosterEntry.objects.filter(team=team, date="2026-02-02").exists()


def test_lead_group_can_assign_empty_duty_cell():
    team = _team("h1t4eok")
    lead = _lead_user("lead_h1t4e", team)
    member = DutyMember.objects.create(team=team, slack_user_id="U1", display_name="A")

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:duty_page_assign_cell", args=[team.id, "2026-02-02", "default"]),
        {"member_id": member.id},
    )
    assert resp.status_code == 302
    assert DutyRosterEntry.objects.filter(team=team, date="2026-02-02").exists()


def test_superuser_bypasses_permission_check():
    """A superuser (same as with the stock ModelAdmin) doesn't need an
    explicit Permission object — has_perms is always True for them."""
    su = User.objects.create_superuser("su_dashperm", "su@example.org", "x")
    team = _team("perm4")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_add_path"),
        {"team": team.id, "name": "СУ-тип", "description": ""},
    )
    assert resp.status_code == 302
    assert IntakePath.objects.filter(team=team, name="СУ-тип").exists()
