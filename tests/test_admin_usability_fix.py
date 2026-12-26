"""Final usability regressions against scoped admin HTTP paths and runtime settings."""
from unittest.mock import patch

import pytest
from django.contrib import admin
from django.contrib.auth.models import Permission, User
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils.translation import override

from core.dashboards import _build_wizard_preview, _duty_role_mismatch, setup_checklist
from core.models import BotSettings, DutyMember, DutyRosterEntry, IntakePath, Team, TeamMembership, Zone
from core.services.duty.roster import team_today
from core.team_management import TeamForm

pytestmark = pytest.mark.django_db


def operator(client, *, superuser=True):
    user = User.objects.create_user(username="fix-operator", is_staff=True, is_superuser=superuser)
    if not superuser:
        user.user_permissions.set(Permission.objects.filter(content_type__app_label="core"))
    client.force_login(user)
    return user


def test_menu_keeps_selected_scoped_team(client):
    """Moving via sidebar must not silently switch a selected team to the first one."""
    user = operator(client)
    Team.objects.create(trigger="aaa", internal_channel_id="C_A")
    selected = Team.objects.create(trigger="zzz", internal_channel_id="C_Z")
    request = RequestFactory().get("/admin/", {"team": selected.pk})
    request.user = user
    models = next(app for app in admin.site.get_app_list(request) if app["app_label"] == "core")["models"]
    urls = {item["object_name"]: item["admin_url"] for item in models}
    for key in ("view-teams", "view-duty_page", "view-intake_tree", "view-analytics_team_load",
                "view-analytics_member_load"):
        assert f"team={selected.pk}" in urls[key]
    assert f"team__id__exact={selected.pk}" in urls["Request"]
    assert setup_checklist(user, selected.pk)["steps"][0]["url"].endswith(f"?team={selected.pk}")


def test_menu_never_propagates_foreign_or_invalid_scope(client):
    """Untrusted URL scope cannot appear as a navigation context for another team's lead."""
    user = operator(client, superuser=False)
    own = Team.objects.create(trigger="own", internal_channel_id="C_O")
    foreign = Team.objects.create(trigger="foreign", internal_channel_id="C_F")
    TeamMembership.objects.create(user=user, team=own)
    for raw in (str(foreign.pk), "bad", "1&team=999", "²"):
        request = RequestFactory().get("/admin/", {"team": raw})
        request.user = user
        core = next(app for app in admin.site.get_app_list(request) if app["app_label"] == "core")
        assert all("?team=" not in item["admin_url"] for item in core["models"])


def test_schema_import_preselects_only_accessible_team(client):
    """A routing import opened from a team retains its team instead of an empty selector."""
    user = operator(client, superuser=False)
    team = Team.objects.create(trigger="own", internal_channel_id="C_O")
    foreign = Team.objects.create(trigger="foreign", internal_channel_id="C_F")
    TeamMembership.objects.create(user=user, team=team)
    response = client.get(reverse("admin:intake_schema_import"), {"team": team.pk})
    assert str(response.context["form"]["team"].value()) == str(team.pk)
    assert f'{reverse("admin:intake_tree")}?team={team.pk}' in response.content.decode()
    response = client.get(reverse("admin:intake_schema_import"), {"team": foreign.pk})
    assert response.status_code == 404


def test_preview_matches_runtime_parent_topics_and_department_form(client):
    """Departments belong inside their parent's form, never beside top-level topics."""
    operator(client)
    team = Team.objects.create(trigger="preview", internal_channel_id="C_P")
    path = IntakePath.objects.create(team=team, name="Question")
    topic = Zone.objects.create(team=team, intake_path=path, name="Computers")
    child = Zone.objects.create(team=team, intake_path=path, parent=topic, name="Laptops")
    Zone.objects.create(team=team, intake_path=path, parent=topic, name="Disabled", is_active=False)
    preview = _build_wizard_preview(team)
    rows = preview["wizard_paths"][0]["rows"]
    assert [row["zone"] for row in rows] == [topic]
    assert rows[0]["departments"] == [child]
    response = client.get(reverse("admin:intake_tree"), {"team": team.pk, "tab": "preview"})
    assert response.context["wizard_preview_json"]["paths"][0]["zones"] == [{"id": topic.pk, "isForm": True}]
    assert f'<option value="{child.pk}">Laptops</option>' in response.content.decode()
    assert "Disabled" not in response.content.decode()
    path.is_active = False
    path.save()
    assert _build_wizard_preview(team)["zones"] == [topic]
    legacy = client.get(reverse("admin:intake_tree"), {"team": team.pk, "tab": "preview"})
    # Runtime legacy flow never supplies department_options; duty stays on the topic.
    assert f'<option value="{child.pk}">' not in legacy.content.decode()


def test_team_inheritance_choices_and_explicit_values():
    """Unknown/blank must identify inheritance while false and zero remain saved overrides."""
    team = Team.objects.create(trigger="inherit", internal_channel_id="C_I", skip_weekends=False, auto_close_hours=0)
    with override("en"):
        form = TeamForm(instance=team)
        assert dict(form.fields["skip_weekends"].widget.choices)["unknown"] == "Inherit"
        assert dict(form.fields["language"].choices)[""] == "Inherit"
        assert "No (this team)" in form.fields["skip_weekends"].help_text
        assert "0 (this team)" in form.fields["auto_close_hours"].help_text
    data = {"trigger": team.trigger, "internal_channel_id": "C_I", "duty_tz": "UTC", "skip_weekends": "false",
            "auto_close_hours": "0", "language": ""}
    form = TeamForm(data, instance=team)
    assert form.is_valid(), form.errors
    form.save()
    team.refresh_from_db()
    assert team.skip_weekends is False and team.auto_close_hours == 0


def test_advanced_team_form_uses_inheritance_choices(client):
    """Legacy advanced edit retains the same explicit inheritance choices as the task form."""
    user = operator(client)
    team = Team.objects.create(trigger="advanced", internal_channel_id="C_A")
    request = RequestFactory().get("/admin/")
    request.user = user
    with override("en"):
        form = admin.site._registry[Team].get_form(request, team)(instance=team)
        assert dict(form.fields["skip_weekends"].widget.choices)["unknown"] == "Inherit"
        assert dict(form.fields["language"].choices)[""] == "Inherit"


def test_direct_preview_uses_separate_path_and_topic_sources(client):
    """Path and Zone IDs may collide, but direct outcomes must use their own modal/reply source."""
    operator(client)
    team = Team.objects.create(trigger="collisions", internal_channel_id="C_C")
    direct = IntakePath.objects.create(id=101, team=team, name="Direct", outcome_type="mirror")
    nested = IntakePath.objects.create(team=team, name="Nested")
    Zone.objects.create(id=101, team=team, intake_path=nested, name="Topic")
    response = client.get(reverse("admin:intake_tree"), {"team": team.pk, "tab": "preview"})
    paths = response.context["wizard_preview_json"]["paths"]
    assert next(path for path in paths if path["id"] == direct.pk)["directOutcome"] == {
        "id": direct.pk, "isForm": True,
    }
    body = response.content.decode()
    assert 'data-scb-direct-modal-for="101"' in body and 'data-scb-modal-for="101"' in body


def test_connectivity_return_links_keep_team_scope(client):
    """Returning from a read-only connection page reopens the selected team/setup."""
    operator(client)
    team = Team.objects.create(trigger="connections", internal_channel_id="C_C")
    response = client.get(reverse("admin:connectivity_check", args=[team.pk]))
    assert response.status_code == 200
    body = response.content.decode()
    assert f'{reverse("admin:teams")}?team={team.pk}' in body
    assert f'{reverse("admin:index")}?team={team.pk}' in body


def test_direct_path_duty_role_is_used():
    """A supported direct mirror path with a roster shift must not be reported unused."""
    team = Team.objects.create(trigger="direct", internal_channel_id="C_D")
    IntakePath.objects.create(team=team, name="Ask", outcome_type="mirror", duty_role="helpdesk")
    member = DutyMember.objects.create(team=team, display_name="Test", slack_user_id="U_TEST")
    DutyRosterEntry.objects.create(team=team, date=team_today(team), role="helpdesk", member=member)
    assert _duty_role_mismatch(team) == {"roster_only": [], "zone_only": []}


@pytest.mark.parametrize("stage", ["preview", "apply"])
def test_invalid_global_json_keeps_editable_input_without_writes(client, stage):
    """Parsing errors must leave pasted configuration available for correction in both stages."""
    operator(client)
    Team.objects.create(trigger="unchanged", internal_channel_id="C_U")
    before = list(Team.objects.values())
    response = client.post(reverse("admin:config_import"), {"stage": stage, "raw_text": "{bad-json"})
    assert response.status_code == 200 and response.context["format_error"]
    assert response.context["form"]["raw_text"].value() == "{bad-json"
    assert "{bad-json</textarea>" in response.content.decode()
    assert list(Team.objects.values()) == before


def test_global_form_uses_runtime_effective_source_without_losing_false_zero(client):
    """Blank global overrides expose server fallback; false and zero stay global values."""
    user = operator(client)
    settings = BotSettings.load()
    settings.language = ""
    settings.skip_weekends = False
    settings.auto_close_hours = 0
    settings.save()
    request = RequestFactory().get("/admin/")
    request.user = user
    from core.services.settings_resolver import ALL_SETTINGS, get_setting_with_source
    model_admin = admin.site._registry[BotSettings]
    with override("en"), override_settings(BOT_LANGUAGE="en"):
        with patch("core.services.settings_resolver.get_setting_with_source",
                   wraps=get_setting_with_source) as resolver:
            form = model_admin.get_form(request, settings)(instance=settings)
            assert {call.args[0] for call in resolver.call_args_list} == ALL_SETTINGS.intersection(form.fields)
        assert "en (server configuration)" in form.fields["language"].help_text
        assert "No (global settings)" in form.fields["skip_weekends"].help_text
        assert "0 (global settings)" in form.fields["auto_close_hours"].help_text


def test_legacy_preview_matches_slack_options_and_recipients_at_the_limit(client):
    import re
    from bolt.blocks.request_modal import _zone_block

    operator(client)
    team = Team.objects.create(trigger="legacy", internal_channel_id="C_LEGACY")
    zones = Zone.objects.bulk_create([
        Zone(team=team, name=f"Topic {i}", duty_role=f"role-{i}", sort_order=i) for i in range(101)
    ])
    client.cookies["django_language"] = "en"
    page = client.get(reverse("admin:intake_tree"), {"team": team.pk, "tab": "preview"})
    preview = page.context["wizard_preview"]
    slack = _zone_block(zones)[0]["element"]["options"]
    expected = [option["value"] for option in slack]
    assert len(expected) == 100
    assert [str(zone.pk) for zone in preview["zones"]] == expected
    assert [str(pk) for pk, _ in preview["zone_recipients"]] == expected
    html = page.content.decode()
    options = html.split("data-scb-route", 1)[1].split("</select>", 1)[0]
    assert re.findall(r'<option value="(\d+)">', options) == expected
    assert "Topic 100" not in html and "role-100" not in html
    assert "first 100" in html and "101" in html
