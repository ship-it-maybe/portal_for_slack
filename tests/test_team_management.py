"""Evidence: team workspace, dynamic group grants and confirmed history deletion."""

import pytest
from time import time
from django.apps import apps
from django.contrib.auth.models import Group, Permission, User
from django.core import signing
from django.db.models.deletion import ProtectedError
from django.urls import reverse
from django.utils import timezone

from core.models import (
    DutyCalendar, DutyMember, DutyRosterEntry, IntakeOutcomeLog, IntakePath, IntakeTemplate,
    MirrorEvent, Request, RequestEpisode, Team, TeamMembership, Zone,
)
from core.services import analytics

pytestmark = pytest.mark.django_db


def test_creation_focuses_on_one_new_team_and_the_first_save(client):
    _login(client)
    Team.objects.create(trigger="others", internal_channel_id="C123456", created_by="test")
    page = client.get(reverse("admin:teams"), {"new": 1})
    html = page.content.decode()
    assert page.context["team"] is None
    assert 'id="team-picker"' not in html
    assert html.index('id="team-save"') < html.index('id="settings-accepting"')
    assert 'id="settings-sla" open' not in html


@pytest.mark.parametrize("word", ["docs", "helpdesk"])
def test_draft_round_trips_through_trigger_parser(client, word):
    """A first save must produce a disabled team with a command the bot recognizes."""
    from core.services.trigger_parser import parse_trigger_any

    _login(client)
    url = reverse("admin:teams")
    response = client.get(url, {"new": "1"})
    assert response.context["form"]["is_active"].value() is False
    html = response.content.decode()
    assert 'id="team-command-example"' in html and "!docs" not in html
    assert html.count('id="team-save"') == 1
    assert html.count('type="submit" class="scb-btn scb-btn--primary"') == 1
    payload = {"action": "save", "trigger": word, "trigger_prefix": "~",
               "internal_channel_id": "C0123ABCDEF", "duty_tz": "Europe/Moscow"}
    assert client.post(url, payload).status_code == 302
    team = Team.objects.get(trigger=word)
    assert not team.is_active
    assert parse_trigger_any(f"~{team.trigger} example", [team.trigger_prefix]).trigger == word
    response = client.get(url, {"team": team.pk})
    assert f"~{word}" in response.content.decode()


@pytest.mark.parametrize("field,value", [
    ("trigger", "аб"), ("trigger", "47"), ("trigger", "~docs"),
    ("trigger", "docs.more"), ("internal_channel_id", "https://slack.com/C0123ABCDEF"),
    ("internal_channel_id", "#channel"), ("internal_channel_id", "C01 ABC"),
])
def test_invalid_team_routing_gets_field_error(client, field, value):
    """Do not store plausible looking commands or channel links the bot cannot use."""
    _login(client)
    payload = {"action": "save", "trigger": "docs", "trigger_prefix": "~",
               "internal_channel_id": "C0123ABCDEF", "duty_tz": "UTC", field: value}
    response = client.post(reverse("admin:teams"), payload)
    assert response.status_code == 200
    assert field in response.context["form"].errors
    assert not Team.objects.exists()


def test_can_disable_legacy_team(client):
    """Malformed historic routing cannot prevent an owner from stopping requests."""
    _login(client)
    team = Team.objects.create(trigger="аб", internal_channel_id="#old", created_by="test")
    payload = {"action": "save", "team": team.pk, "trigger": team.trigger,
               "internal_channel_id": team.internal_channel_id, "duty_tz": "UTC"}
    assert client.post(reverse("admin:teams"), payload).status_code == 302
    team.refresh_from_db()
    assert not team.is_active
    payload.update(trigger="docs", internal_channel_id="C0123ABCDEF", is_active="on")
    assert client.post(reverse("admin:teams"), payload).status_code == 302
    team.refresh_from_db()
    assert team.trigger == "docs" and team.is_active


def test_preview_uses_unsaved_settings_and_reveals_errors(client):
    """Preview is a read-only POST; invalid hidden settings must remain visible."""
    _login(client)
    payload = {"action": "preview", "trigger": "docs", "trigger_prefix": "~",
               "internal_channel_id": "C0123ABCDEF", "duty_tz": "Europe/Moscow",
               "work_day_start": "08:00", "work_day_end": "17:00", "skip_weekends": "true",
               "sla_normal_hours": "72", "auto_close_hours": "48", "auto_close_unanswered": "True",
               "preview_start": "2026-12-14T08:00", "preview_urgency": "normal"}
    response = client.post(reverse("admin:teams"), payload)
    assert response.status_code == 200
    assert not Team.objects.exists()
    example = response.context["timing_example"]
    assert example["deadline"].isoformat() == "2026-12-23T17:00:00+03:00"
    assert example["close_threshold"].isoformat() == "2026-12-16T08:00:00+03:00"
    html = response.content.decode()
    assert html.index('id="timing-example"') < html.index('id="id_sla_normal_hours"')
    assert 'id="premature-closing"' in html
    solution = client.post(reverse("admin:teams"), {**payload, "resolution_workflow": "True"})
    assert solution.context["timing_example"]["close_threshold"] is None
    assert 'id="premature-closing"' not in solution.content.decode()
    assert not Team.objects.exists()
    payload["sla_normal_hours"] = "bad"
    response = client.post(reverse("admin:teams"), payload)
    assert response.context["form"].errors["sla_normal_hours"]
    assert next(s for s in response.context["form_sections"] if s["key"] == "sla")["open"]


def test_full_admin_uses_same_routing_validation(client):
    """Advanced configuration cannot bypass the rules of the compact workspace."""
    from django.contrib import admin
    from django.test import RequestFactory

    user = _login(client)
    request = RequestFactory().get("/admin/core/team/add/")
    request.user = user
    form_class = admin.site._registry[Team].get_form(request)
    form = form_class({"trigger": "аб", "internal_channel_id": "#channel", "duty_tz": "UTC",
                       "created_by": "test"})
    assert not form.is_valid()
    assert {"trigger", "internal_channel_id"} <= form.errors.keys()
    assert form_class()["is_active"].value() is False
    team = Team.objects.create(trigger="47", internal_channel_id="#legacy", created_by="test")
    form_class = admin.site._registry[Team].get_form(request, team)
    form = form_class({"trigger": team.trigger, "internal_channel_id": team.internal_channel_id,
                       "duty_tz": "UTC", "created_by": "test"}, instance=team)
    assert form.is_valid(), form.errors
    form.save()
    team.refresh_from_db()
    assert not team.is_active


def test_legacy_routing_can_preview_and_save_without_accidental_reactivation(client):
    """Historic active routing survives unrelated edits; stopped bad routing cannot be reenabled."""
    _login(client)
    team = Team.objects.create(trigger="аб", internal_channel_id="C_legacy", created_by="test")
    payload = {"action": "preview", "team": team.pk, "trigger": team.trigger,
               "internal_channel_id": team.internal_channel_id, "duty_tz": "UTC", "is_active": "on",
               "sla_normal_hours": "4", "preview_start": "2026-12-14T08:00"}
    response = client.post(reverse("admin:teams"), payload)
    assert response.status_code == 200
    assert response.context["timing_example"]
    team.refresh_from_db()
    assert team.sla_normal_hours is None and team.is_active
    payload["action"] = "save"
    assert client.post(reverse("admin:teams"), payload).status_code == 302
    team.refresh_from_db()
    assert team.sla_normal_hours == 4
    payload.pop("is_active")
    assert client.post(reverse("admin:teams"), payload).status_code == 302
    payload["is_active"] = "on"
    response = client.post(reverse("admin:teams"), payload)
    assert {"trigger", "internal_channel_id"} <= response.context["form"].errors.keys()
    team.refresh_from_db()
    assert not team.is_active


def test_timing_preview_does_not_probe_sheet_url(client, monkeypatch):
    """A calculation must not execute the model's live Sheets check or lose an unsaved URL."""
    from unittest.mock import Mock

    _login(client)
    probe = Mock(side_effect=AssertionError("Preview must stay local"))
    monkeypatch.setattr("core.services.duty.sheet_sync.check_sheet_url_live", probe)
    sheet = "https://docs.google.com/spreadsheets/d/test/edit"
    payload = {"action": "preview", "trigger": "docs", "internal_channel_id": "C0123ABCDEF",
               "duty_tz": "UTC", "duty_sheet_url": sheet, "sla_normal_hours": "4"}
    response = client.post(reverse("admin:teams"), payload)
    assert response.status_code == 200
    assert response.context["timing_example"]
    assert response.context["form"]["duty_sheet_url"].value() == sheet
    probe.assert_not_called()
    assert not Team.objects.exists()


@pytest.mark.parametrize("field", ["sla_normal_hours", "sla_urgent_hours"])
@pytest.mark.parametrize("value", ["0", "1", "", "24"])
def test_preview_and_save_apply_same_deadline_rules(client, field, value):
    _login(client)
    payload = {"trigger": "docs", "internal_channel_id": "C0123ABCDEF", "duty_tz": "UTC",
               "preview_start": "2026-12-18T18:00", field: value}
    url = reverse("admin:teams")
    preview = client.post(url, {**payload, "action": "preview"})
    save = client.post(url, {**payload, "action": "save"})
    if value == "0":
        assert field in preview.context["form"].errors
        assert field in save.context["form"].errors
        assert not Team.objects.exists()
    else:
        assert preview.context["timing_example"]
        assert save.status_code == 302
        team = Team.objects.get(trigger="docs")
        assert getattr(team, field) == (int(value) if value else None)


def test_new_team_preview_keeps_unanswered_question_open(client):
    _login(client)
    response = client.post(reverse("admin:teams"), {
        "action": "preview", "trigger": "docs", "internal_channel_id": "C0123ABCDEF", "duty_tz": "UTC",
        "preview_start": "2026-12-18T18:00", "sla_normal_hours": "24", "auto_close_hours": "48",
    })
    example = response.context["timing_example"]
    assert example["deadline"].isoformat() == "2026-12-23T15:00:00+00:00"
    assert example["close_threshold"] is None
    assert example["answer_threshold"].isoformat() == "2026-12-20T18:00:00+00:00"
    assert 'id="premature-closing"' not in response.content.decode()


@pytest.fixture(autouse=True)
def _local_cache(settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def _team(trigger="support"):
    return Team.objects.create(trigger=trigger, internal_channel_id="C" + trigger, created_by="test")


def _request(team, status="closed"):
    return Request.objects.create(
        team=team, status=status, source_channel_id="Csource", source_root_ts=str(team.pk),
        source_invocation_ts="1.1", author_user_id="Uauthor",
    )


def _login(client, superuser=True, permissions=()):
    user = User.objects.create_user("owner", is_staff=True, is_superuser=superuser)
    user.user_permissions.set(Permission.objects.filter(codename__in=permissions))
    client.force_login(user)
    return user


def _group_grant(team, group):
    return apps.get_model("core", "TeamGroupMembership").objects.create(team=team, group=group)


def _delete_data(client, team):
    response = client.get(reverse("admin:team_delete", args=[team.pk]))
    assert response.status_code == 200
    return {"confirmation_token": response.context["confirmation_token"], "confirm_name": team.trigger,
            "confirm": "yes"}


def test_teams_page_scopes_and_saves_without_foreign_writes(client):
    """Evidence: lead can edit a granted team but cannot forge a foreign team ID."""
    user = _login(client, False, ("view_team", "change_team"))
    own, foreign = _team(), _team("foreign")
    TeamMembership.objects.create(user=user, team=own)
    response = client.get(reverse("admin:teams"))
    assert response.status_code == 200
    assert list(response.context["teams"]) == [own]
    payload = {"action": "save", "team": own.pk, "trigger": own.trigger,
               "internal_channel_id": "Cchanged", "duty_tz": "UTC", "is_active": "on"}
    assert client.post(reverse("admin:teams"), payload).status_code == 302
    own.refresh_from_db()
    assert own.internal_channel_id == "Cchanged"
    payload["team"] = foreign.pk
    assert client.post(reverse("admin:teams"), payload).status_code == 404
    foreign.refresh_from_db()
    assert foreign.internal_channel_id == "Cforeign"


def test_team_workspace_requires_model_permission_and_superuser_to_create(client):
    """Evidence: a row grant grants scope only; it never replaces model permissions."""
    user = _login(client, False)
    TeamMembership.objects.create(user=user, team=_team())
    assert client.get(reverse("admin:teams")).status_code == 403
    assert client.post(reverse("admin:teams"), {"action": "save", "trigger": "new"}).status_code == 403


def test_superuser_creates_team_with_validated_form(client):
    """Evidence: the primary workspace creates real teams and rejects invalid fields."""
    _login(client)
    url = reverse("admin:teams")
    payload = {"action": "save", "trigger": "new", "internal_channel_id": "Cnew",
               "duty_tz": "UTC", "is_active": "on"}
    assert client.post(url, payload).status_code == 302
    assert Team.objects.get(trigger="new").created_by == "django-admin"
    payload["trigger"] = ""
    assert client.post(url, payload).status_code == 200
    assert Team.objects.count() == 1


def test_group_grant_is_dynamic_across_scoped_consumers(client):
    """Evidence: removing group membership immediately removes all team visibility."""
    user = _login(client, False, ("view_team", "change_team", "view_request", "view_zone"))
    own, foreign = _team(), _team("foreign")
    group = Group.objects.create(name="Support leads")
    user.groups.add(group)
    _group_grant(own, group)
    req = _request(own)
    _request(foreign)
    zone = Zone.objects.create(team=own, name="own")
    Zone.objects.create(team=foreign, name="foreign")
    assert analytics.user_team_ids(user) == [own.pk]
    assert list(analytics.scoped_request_qs(user)) == [req]
    assert list(analytics.scoped_zones(user)) == [zone]
    response = client.get(reverse("admin:core_team_changelist"))
    assert list(response.context["cl"].queryset) == [own]
    assert client.get(reverse("admin:teams"), {"team": foreign.pk}).status_code == 404
    user.groups.remove(group)
    assert analytics.user_team_ids(user) == []
    assert not analytics.scoped_request_qs(user).exists()
    assert client.get(reverse("admin:teams"), {"team": own.pk}).status_code == 404
    assert client.get(reverse("admin:core_team_change", args=[own.pk])).status_code == 302


def test_group_scope_deduplicates_direct_grant_and_preserves_model_permissions(client):
    """Evidence: a group row grant cannot expose model pages without model permissions."""
    user = _login(client, False)
    team, group = _team(), Group.objects.create(name="Scope only")
    user.groups.add(group)
    _group_grant(team, group)
    TeamMembership.objects.create(user=user, team=team)
    assert analytics.user_team_ids(user) == [team.pk]
    assert client.get(reverse("admin:core_team_changelist")).status_code == 403
    assert client.get(reverse("admin:teams")).status_code == 403


def test_superuser_manages_individual_and_group_grants_without_changing_roles(client):
    """Evidence: access grants use employees/groups but do not promote accounts or permissions."""
    _login(client)
    team = _team()
    employee = User.objects.create_user("employee", is_staff=True)
    group = Group.objects.create(name="Helpdesk")
    url = reverse("admin:team_access")
    assert client.post(url, {"action": "grant_user", "team": team.pk, "user": employee.pk}).status_code == 302
    assert TeamMembership.objects.filter(team=team, user=employee).exists()
    assert client.post(url, {"action": "grant_group", "team": team.pk, "group": group.pk}).status_code == 302
    assert apps.get_model("core", "TeamGroupMembership").objects.filter(team=team, group=group).exists()
    employee.refresh_from_db()
    assert not employee.is_superuser
    assert not employee.user_permissions.exists()
    assert not group.permissions.exists()
    response = client.get(url, {"team": team.pk})
    assert reverse("admin:auth_user_changelist") in response.content.decode()
    assert reverse("admin:auth_group_changelist") in response.content.decode()
    assert client.post(url, {"action": "revoke_user", "team": team.pk, "user": employee.pk}).status_code == 302
    assert client.post(url, {"action": "revoke_group", "team": team.pk, "group": group.pk}).status_code == 302
    assert not TeamMembership.objects.filter(team=team).exists()
    assert not apps.get_model("core", "TeamGroupMembership").objects.filter(team=team).exists()


def test_access_and_permanent_delete_are_superuser_only_even_with_all_permissions(client):
    """Evidence: scoped leaders cannot delegate access or delete teams through custom routes."""
    user = _login(client, False)
    user.user_permissions.set(Permission.objects.all())
    team = _team()
    TeamMembership.objects.create(user=user, team=team)
    for url in (reverse("admin:team_access"), reverse("admin:team_delete", args=[team.pk])):
        assert client.get(url).status_code == 403
        assert client.post(url, {"confirm": "yes", "confirm_name": team.trigger}).status_code == 403
    assert client.get(reverse("admin:core_team_delete", args=[team.pk])).status_code == 403
    assert Team.objects.filter(pk=team.pk).exists()


@pytest.mark.parametrize("missing", ["confirmation_token", "confirm_name", "confirm"])
def test_team_delete_requires_explicit_bound_confirmation(client, missing):
    """Evidence: GET never deletes and every confirmation input is required server-side."""
    _login(client)
    team = _team()
    _request(team)
    payload = _delete_data(client, team)
    payload.pop(missing)
    assert client.post(reverse("admin:team_delete", args=[team.pk]), payload).status_code == 400
    assert Team.objects.filter(pk=team.pk).exists()
    assert Request.objects.filter(team=team).exists()


def test_delete_token_cannot_target_different_team(client):
    """Evidence: a copied confirmation token cannot authorize deletion of another team."""
    _login(client)
    team, other = _team(), _team("other")
    payload = _delete_data(client, team)
    payload["confirm_name"] = other.trigger
    assert client.post(reverse("admin:team_delete", args=[other.pk]), payload).status_code == 400
    assert Team.objects.count() == 2


def test_delete_confirmation_cannot_be_reused_after_rename(client):
    """Evidence: confirmation authorizes the current team identity, not a renamed team."""
    _login(client)
    team = _team()
    payload = _delete_data(client, team)
    team.trigger = "renamed"
    team.save(update_fields=["trigger"])
    payload["confirm_name"] = team.trigger
    assert client.post(reverse("admin:team_delete", args=[team.pk]), payload).status_code == 400
    assert Team.objects.filter(pk=team.pk).exists()


def test_delete_confirmation_expires_after_fifteen_minutes(client, monkeypatch):
    """Evidence: an old confirmation cannot silently authorize a later destructive POST."""
    _login(client)
    team = _team()
    with monkeypatch.context() as patch:
        patch.setattr(signing.TimestampSigner, "timestamp", lambda self: signing.b62_encode(int(time()) - 901))
        payload = _delete_data(client, team)
    assert client.post(reverse("admin:team_delete", args=[team.pk]), payload).status_code == 400
    assert Team.objects.filter(pk=team.pk).exists()


@pytest.mark.parametrize("status", ["open", "answered"])
def test_team_delete_rejects_every_nonclosed_status(client, status):
    """Evidence: answered requests remain active and forbid irreversible team deletion."""
    _login(client)
    team = _team()
    _request(team, status)
    payload = _delete_data(client, team)
    assert client.post(reverse("admin:team_delete", args=[team.pk]), payload).status_code == 409
    assert Team.objects.filter(pk=team.pk).exists()
    assert Request.objects.filter(team=team).exists()


def test_confirmed_team_delete_removes_closed_history_and_configuration_only(client):
    """Evidence: confirmed deletion cascades closed history and grants, preserving foreign data."""
    user = _login(client)
    team, foreign = _team(), _team("foreign")
    req, foreign_req = _request(team), _request(foreign)
    RequestEpisode.objects.create(request=req, seq=1, kind="initial", started_at=timezone.now())
    template = IntakeTemplate.objects.create(team=team, key="reply", text="Reply")
    path = IntakePath.objects.create(team=team, name="Support", template=template)
    zone = Zone.objects.create(team=team, name="domain", intake_path=path)
    MirrorEvent.objects.create(request=req, direction="source->internal", src_ts="1", dst_ts="2")
    DutyCalendar.objects.create(team=team, name="Primary", calendar_id="calendar")
    member = DutyMember.objects.create(team=team, slack_user_id="Uduty")
    DutyRosterEntry.objects.create(team=team, date=timezone.now().date(), member=member)
    IntakeOutcomeLog.objects.create(
        team=team, intake_path=path, zone=zone, outcome_type="suggest", slack_user_id="Uauthor",
    )
    TeamMembership.objects.create(team=team, user=user)
    group = Group.objects.create(name="Keep group")
    _group_grant(team, group)
    payload = _delete_data(client, team)
    team_id = team.pk
    response = client.post(reverse("admin:team_delete", args=[team_id]), payload)
    assert response.status_code == 302
    assert not Team.objects.filter(pk=team_id).exists()
    assert not RequestEpisode.objects.exists()
    assert not Zone.objects.exists()
    for model in (MirrorEvent, DutyCalendar, DutyMember, DutyRosterEntry, IntakeOutcomeLog, IntakePath, IntakeTemplate):
        assert not model.objects.exists()
    assert Request.objects.filter(pk=foreign_req.pk).exists()
    assert Group.objects.filter(pk=group.pk).exists()
    assert User.objects.filter(pk=user.pk).exists()


def test_generic_team_delete_keeps_request_protection():
    """Evidence: only the explicit confirmation flow may erase closed request history."""
    team = _team()
    _request(team)
    with pytest.raises(ProtectedError):
        team.delete()


def test_team_delete_rolls_back_history_when_configuration_is_protected(client, monkeypatch):
    """Evidence: a late protected relation must roll back the earlier history deletion."""
    _login(client)
    team = _team()
    req = _request(team)
    payload = _delete_data(client, team)

    def protected_delete(self, *args, **kwargs):
        raise ProtectedError("protected", [self])

    monkeypatch.setattr(Team, "delete", protected_delete)
    assert client.post(reverse("admin:team_delete", args=[team.pk]), payload).status_code == 409
    assert Team.objects.filter(pk=team.pk).exists()
    assert Request.objects.filter(pk=req.pk).exists()


def test_group_grant_admin_is_superuser_only(client):
    """Evidence: granting model permissions cannot bypass the superuser access boundary."""
    user = _login(client, False)
    user.user_permissions.set(Permission.objects.all())
    assert client.get(reverse("admin:core_teamgroupmembership_changelist")).status_code == 403


def test_staff_with_auth_permissions_cannot_escalate_via_users_or_groups(client):
    """Evidence: hiding auth menus did not secure direct role/group mutation URLs."""
    user = _login(client, False)
    user.user_permissions.set(Permission.objects.all())
    group = Group.objects.create(name="Privileged team")
    _group_grant(_team(), group)
    assert client.get(reverse("admin:auth_user_change", args=[user.pk])).status_code == 200
    assert client.post(reverse("admin:auth_user_change", args=[user.pk]), {
        "username": user.username, "is_staff": "on", "is_active": "on", "groups": [group.pk],
        "is_superuser": "on",
    }).status_code == 403
    assert client.get(reverse("admin:auth_user_add")).status_code == 403
    assert client.get(reverse("admin:auth_group_change", args=[group.pk])).status_code == 403
    assert client.post(reverse("admin:auth_group_change", args=[group.pk]), {"name": "changed"}).status_code == 403
    user.refresh_from_db()
    assert not user.is_superuser and not user.groups.exists()


def test_group_scope_reaches_duty_routing_request_and_analytics_consumers(client):
    """Evidence: both admin and task pages honor group scope and reject foreign writes."""
    user = _login(client, False)
    user.user_permissions.set(Permission.objects.all())
    own, foreign = _team(), _team("foreign")
    group = Group.objects.create(name="Leads")
    user.groups.add(group)
    grant = _group_grant(own, group)
    own_req, foreign_req = _request(own), _request(foreign)
    own_zone = Zone.objects.create(team=own, name="Own")
    foreign_zone = Zone.objects.create(team=foreign, name="Foreign")
    own_member = DutyMember.objects.create(team=own, slack_user_id="Uown", display_name="Own")
    foreign_member = DutyMember.objects.create(team=foreign, slack_user_id="Uforeign", display_name="Foreign")
    response = client.get(reverse("admin:core_request_changelist"))
    assert list(response.context["cl"].queryset) == [own_req]
    response = client.get(reverse("admin:analytics_team_load"))
    assert list(response.context["teams"]) == [own]
    response = client.get(reverse("admin:core_zone_add"))
    assert list(response.context["adminform"].form.fields["team"].queryset) == [own]
    assert client.post(reverse("admin:intake_tree_toggle_zone", args=[own_zone.pk])).status_code == 302
    assert client.post(reverse("admin:intake_tree_toggle_zone", args=[foreign_zone.pk])).status_code == 404
    for team, member, expected in ((own, own_member, 302), (foreign, foreign_member, 404)):
        assert client.post(reverse("admin:duty_page_edit_member", args=[team.pk]), {
            "member_id": member.pk, "display_name": "Changed",
        }).status_code == expected
    foreign_zone.refresh_from_db()
    foreign_member.refresh_from_db()
    assert foreign_zone.is_active and foreign_member.display_name == "Foreign"
    grant.delete()
    assert client.post(reverse("admin:intake_tree_toggle_zone", args=[own_zone.pk])).status_code == 404
    assert client.post(reverse("admin:duty_page_edit_member", args=[own.pk]), {
        "member_id": own_member.pk, "display_name": "Denied",
    }).status_code == 404
    assert not client.get(reverse("admin:core_request_changelist")).context["cl"].queryset.exists()
    assert Request.objects.filter(pk=foreign_req.pk).exists()


@pytest.mark.parametrize("language", ["ru", "en"])
def test_team_workspaces_translate_controls_forms_and_validation(client, language):
    """Evidence: team screens and errors follow the active admin language after import."""
    _login(client)
    client.cookies["django_language"] = language
    team = _team()
    expected = {
        "ru": ("Сохранить настройки команды", "Слово команды бота", "Выдать доступ сотруднику",
               "Сотрудник", "Удалить команду и историю", "Неизвестное действие."),
        "en": ("Save team settings", "Team command word", "Grant employee access",
               "Employee", "Delete team and history", "Unknown action."),
    }[language]
    response = client.get(reverse("admin:teams"), {"team": team.pk})
    assert expected[0] in response.content.decode()
    assert str(response.context["form"].fields["trigger"].label) == expected[1]
    response = client.get(reverse("admin:team_access"), {"team": team.pk})
    assert expected[2] in response.content.decode()
    assert str(response.context["form"].fields["user"].label) == expected[3]
    response = client.get(reverse("admin:team_delete", args=[team.pk]))
    assert expected[4] in response.content.decode()
    response = client.post(reverse("admin:teams"), {"action": "unknown"})
    assert response.status_code == 400
    assert response.content.decode() == expected[5]


@pytest.mark.parametrize("language,count,text", [
    ("en", 1, "1 member"), ("en", 2, "2 members"),
    ("ru", 1, "1 участник"), ("ru", 2, "2 участника"), ("ru", 5, "5 участников"),
])
def test_group_member_count_uses_language_plural_rules(client, language, count, text):
    """Evidence: dynamic group summaries use English and all three Russian plural forms."""
    _login(client)
    client.cookies["django_language"] = language
    team = _team()
    group = Group.objects.create(name="Support")
    _group_grant(team, group)
    for index in range(count):
        group.user_set.add(User.objects.create_user(f"employee{index}", is_staff=True))
    response = client.get(reverse("admin:team_access"), {"team": team.pk})
    assert text in response.content.decode()


def test_group_scoped_operator_writes_routing_only_within_granted_teams(client):
    """Evidence: the real routing action uses the same group scope as the team workspace."""
    user = _login(client, False, ("view_team", "change_zone"))
    own, foreign = _team(), _team("foreign")
    group = Group.objects.create(name="Routing operators")
    user.groups.add(group)
    _group_grant(own, group)
    zone, other = Zone.objects.create(team=own, name="Own"), Zone.objects.create(team=foreign, name="Other")
    assert client.post(reverse("admin:intake_tree_toggle_zone", args=[zone.pk])).status_code == 302
    assert client.post(reverse("admin:intake_tree_toggle_zone", args=[other.pk])).status_code == 404
    zone.refresh_from_db()
    other.refresh_from_db()
    assert not zone.is_active and other.is_active
    user.groups.remove(group)
    assert client.post(reverse("admin:intake_tree_toggle_zone", args=[zone.pk])).status_code == 404


def test_team_switch_changes_new_requests_only_and_preserves_old_short_form(client):
    _login(client)
    team, other = _team(), _team("second")
    url = reverse("admin:teams")
    data = {
        "action": "save", "team": team.pk, "trigger": team.trigger,
        "internal_channel_id": team.internal_channel_id, "duty_tz": "UTC", "is_active": "on",
    }
    page = client.get(url, {"team": team.pk})
    assert 'name="resolution_workflow"' in page.content.decode()
    for setting, expected in [("True", True), (None, True), ("False", False)]:
        payload = {**data, "resolution_workflow": setting} if setting else data
        assert client.post(url, payload).status_code == 302
        team.refresh_from_db()
        other.refresh_from_db()
        assert team.resolution_workflow is expected and not other.resolution_workflow
    assert client.post(url, {**data, "resolution_workflow": "not-a-bool"}).status_code == 200
    team.refresh_from_db()
    assert not team.resolution_workflow


def test_inspect_access_tracks_grants_and_permissions_independently(client):
    _login(client)
    team, other = _team(), _team("foreign")
    employee = User.objects.create_user("lead", is_staff=True)
    group = Group.objects.create(name="Editors")
    employee.groups.add(group)
    group.permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=[
        "view_request", "change_team", "add_intakepath", "change_dutyrosterentry", "add_dutyrosterentry",
    ]))
    _group_grant(team, group)
    url = reverse("admin:team_access")
    client.cookies["django_language"] = "en"
    grant = {"team": team.pk, "user": employee.pk}
    response = client.post(url, {**grant, "action": "grant_user"}, follow=True)
    check = response.context["inspection"]
    assert check["direct"] and check["groups"] == ["Editors"]
    assert check["can_enter"] and check["in_scope"]
    assert check["permissions"]["requests"] and check["permissions"]["settings"]
    assert check["permissions"]["add_type"] and check["permissions"]["assign"]
    assert not check["permissions"]["edit_type"] and not check["permissions"]["sync"]
    assert 'id="access-result"' in response.content.decode()
    response = client.post(url, {**grant, "action": "revoke_user"}, follow=True)
    check = response.context["inspection"]
    assert check["in_scope"] and not check["direct"] and check["groups"] == ["Editors"]
    response = client.get(url, {"team": other.pk, "inspect_user": employee.pk})
    check = response.context["inspection"]
    assert not check["in_scope"] and not check["groups"]
    assert not any(check["permissions"].values())
    assert "No access to this team" in response.content.decode()
    group.user_set.remove(employee)
    response = client.get(url, {"team": team.pk, "inspect_user": employee.pk})
    assert not response.context["inspection"]["in_scope"]
    assert not any(response.context["inspection"]["permissions"].values())


@pytest.mark.parametrize("staff,active", [(False, True), (True, False)])
def test_inspect_access_does_not_promise_disabled_accounts_entry(client, staff, active):
    _login(client)
    team = _team()
    employee = User.objects.create_user("member", is_staff=staff, is_active=active)
    TeamMembership.objects.create(team=team, user=employee)
    employee.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="change_team"))
    url = reverse("admin:team_access")
    response = client.get(url, {"team": team.pk, "inspect_user": employee.pk})
    check = response.context["inspection"]
    assert check["direct"] and not check["can_enter"] and not any(check["permissions"].values())
    assert client.get(url, {"team": team.pk, "inspect_user": "bad"}).status_code == 404


def test_inspect_access_never_delegates_inspector_to_staff(client):
    employee = _login(client, superuser=False, permissions=("change_team", "view_user"))
    team = _team()
    TeamMembership.objects.create(team=team, user=employee)
    response = client.get(reverse("admin:team_access"), {"team": team.pk, "inspect_user": employee.pk})
    assert response.status_code == 403
