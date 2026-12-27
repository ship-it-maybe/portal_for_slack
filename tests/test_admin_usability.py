"""Evidence: task forms, selected-team setup and readable request discussions."""

import pytest
from django.contrib import admin
from django.contrib.auth.models import Permission, User
from django.urls import reverse
from django.utils.translation import override

from core.dashboards import setup_checklist
from core.models import (
    BotSettings, DutyCalendar, DutyMember, DutyRosterEntry, IntakePath, Request, Team, TeamMembership, Zone,
)
from core.services.duty.roster import team_today
from core.services.settings_resolver import get_setting
from core.services.team_integrity import check_team, duty_configuration

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("zero_timer", ["auto_close_hours", "auto_close_clarify_hours"])
def test_zero_auto_close_help_matches_runtime(zero_timer, monkeypatch):
    """A zero timeout closes on the next tick; it is not an off switch."""
    from datetime import timedelta
    from unittest.mock import MagicMock

    from django.utils import timezone

    from core import tasks
    from core.team_management import TeamForm

    team = _team(auto_close_hours=48, auto_close_clarify_hours=48, auto_close_unanswered=True)
    setattr(team, zero_timer, 0)
    team.save()
    slack = MagicMock()
    monkeypatch.setattr(tasks, "slack_client", slack)
    requests = []
    for index, (status, awaiting_clarification) in enumerate((("open", False), ("answered", False), ("open", True))):
        requests.append(Request.objects.create(
            team=team, status=status, source_channel_id="C_source", source_root_ts=f"1.{index}",
            author_user_id="U_test", question_text="Synthetic request",
            internal_thread_ts=f"200.{index}",
            last_activity_at=timezone.now() - timedelta(minutes=1),
            last_clarify_at=timezone.now() - timedelta(minutes=1) if awaiting_clarification else None,
        ))
    tasks.auto_close_tick()
    for index, request in enumerate(requests):
        request.refresh_from_db()
        selected = (index == 2) == (zero_timer == "auto_close_clarify_hours")
        assert request.status == ("closed" if selected else ("answered" if index == 1 else "open"))
    assert slack.chat_postMessage.call_count == (1 if zero_timer == "auto_close_clarify_hours" else 2)
    with override("en"):
        assert "Zero closes them on the next check." in str(TeamForm(instance=team).fields[zero_timer].help_text)


def _team(name="help", **kwargs):
    return Team.objects.create(trigger=name, internal_channel_id=f"C_{name}", created_by="test", **kwargs)


def _login(client, *, superuser=True):
    user = User.objects.create_user("operator", is_staff=True, is_superuser=superuser)
    client.force_login(user)
    return user


def test_team_settings_sections_save_reset_and_keep_legacy_partial_post(client):
    _login(client)
    team = _team(sla_normal_hours=7, auto_close_clarify_hours=9)
    BotSettings.objects.update_or_create(pk=1, defaults={"sla_normal_hours": 12})
    response = client.get(reverse("admin:teams"), {"team": team.pk})
    assert {s["key"] for s in response.context["form_sections"]} == {
        "basic", "accepting", "sla", "closing", "duty", "advanced",
    }
    form = response.context["form"]
    assert "sla_normal_hours" in form.fields
    assert "7" in str(form.fields["sla_normal_hours"].help_text)
    payload = {"action": "save", "team": team.pk, "trigger": team.trigger,
               "internal_channel_id": team.internal_channel_id, "duty_tz": "UTC", "is_active": "on"}
    assert client.post(reverse("admin:teams"), payload).status_code == 302
    team.refresh_from_db()
    assert team.sla_normal_hours == 7  # An older consumer must not erase unseen settings.
    assert team.auto_close_clarify_hours == 9
    payload.update({"sla_normal_hours": "", "skip_weekends": "false", "auto_close_hours": "0"})
    assert client.post(reverse("admin:teams"), payload).status_code == 302
    team.refresh_from_db()
    assert team.sla_normal_hours is None
    assert get_setting("sla_normal_hours", team) == 12
    assert team.skip_weekends is False
    assert team.auto_close_hours == 0


def test_team_invalid_settings_show_bound_error_and_do_not_save(client):
    _login(client)
    team = _team()
    response = client.post(reverse("admin:teams"), {
        "action": "save", "team": team.pk, "trigger": "changed", "internal_channel_id": "C_help",
        "duty_tz": "UTC", "sla_normal_hours": "-1", "work_day_start": "20:00", "work_day_end": "09:00",
    })
    assert response.status_code == 200
    assert response.context["form"].errors
    team.refresh_from_db()
    assert team.trigger == "help"


def test_home_checklist_never_combines_team_evidence(client):
    user = _login(client)
    first, second = _team(), _team("second", trigger_prefix="?")
    IntakePath.objects.create(team=first, name="Link", outcome_type="stub_link", target_channel_id="C123LINK")
    Request.objects.create(team=first, source_channel_id="C_source", source_root_ts="1.1",
                           source_invocation_ts="1.1", author_user_id="U1", question_text="old")
    result = setup_checklist(user, second.pk)
    assert result["first_team"] == second
    assert not next(s for s in result["steps"] if s["key"] == "schema")["done"]
    assert not next(s for s in result["steps"] if s["key"] == "bot_tested")["done"]
    assert result["test_command"] == "?second"
    assert result["connection_status"] == "unknown"
    response = client.get(reverse("admin:index"), {"team": second.pk})
    assert response.context["setup_checklist"]["first_team"] == second


def test_home_rejects_out_of_scope_selected_team(client):
    user = _login(client, superuser=False)
    own, foreign = _team(), _team("foreign")
    TeamMembership.objects.create(user=user, team=own)
    assert client.get(reverse("admin:index"), {"team": foreign.pk}).status_code == 404


def test_direct_link_needs_no_directions_or_duty(client):
    user = _login(client)
    team = _team()
    IntakePath.objects.create(team=team, name="Link", outcome_type="stub_link", target_channel_id="C123LINK")
    assert not check_team(team)
    assert next(s for s in setup_checklist(user)["steps"] if s["key"] == "duty")["done"]


def test_duty_ping_requires_its_role_even_with_calendar(client):
    user = _login(client)
    team = _team()
    IntakePath.objects.create(team=team, name="Urgent", outcome_type="duty_ping", duty_role="sos")
    DutyCalendar.objects.create(team=team, name="Calendar", calendar_id="cal", is_default=True)
    member = DutyMember.objects.create(team=team, slack_user_id="U1")
    DutyRosterEntry.objects.create(team=team, member=member, date=team_today(team))
    assert check_team(team)
    assert not next(s for s in setup_checklist(user)["steps"] if s["key"] == "duty")["done"]
    DutyRosterEntry.objects.create(team=team, member=member, date=team_today(team), role="sos")
    assert not check_team(team)
    assert next(s for s in setup_checklist(user)["steps"] if s["key"] == "duty")["done"]


def test_tree_form_ids_are_unique_without_changing_post_names(client):
    _login(client)
    team = _team()
    for name in ("first", "second"):
        path = IntakePath.objects.create(team=team, name=name)
        Zone.objects.create(team=team, name=name, intake_path=path)
    page = client.get(reverse("admin:intake_tree"), {"team": team.pk})
    ids = []
    for row in page.context["paths"]:
        forms = [row["rename_form"], row["outcome_form"], row["add_zone_form"]]
        forms.extend(form for child in row["rows"] for key, form in child.items() if key.endswith("_form"))
        for form in forms:
            ids.extend(field.id_for_label for field in form)
            assert form.prefix is None
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("button", ["_save", "_continue"])
@pytest.mark.parametrize("from_duty", [True, False])
def test_advanced_team_form_returns_to_team_after_save(client, button, from_duty):
    _login(client)
    team = _team()
    url = reverse("admin:core_team_change", args=[team.pk]) + ("?from_duty=1" if from_duty else "?return_to_team=1")
    page = client.get(url)
    form = page.context["adminform"].form
    data = {name: field.value() if field.value() is not None else "" for name, field in ((f.name, f) for f in form)}
    data["is_active"] = "on"
    data[button] = "Save"
    for inline in page.context["inline_admin_formsets"]:
        prefix = inline.formset.prefix
        data.update({f"{prefix}-TOTAL_FORMS": 0, f"{prefix}-INITIAL_FORMS": 0})
    response = client.post(url, data)
    assert response.status_code == 302, response.context and response.context["adminform"].form.errors
    target = (f"{reverse('admin:duty_page')}?team={team.pk}#source-gcal" if from_duty
              else f"{reverse('admin:teams')}?team={team.pk}")
    expected = target if button == "_save" else url
    assert response.url == expected


def test_manual_roster_clears_calendar_warning():
    team = _team()
    IntakePath.objects.create(team=team, name="Ask", outcome_type="mirror")
    member = DutyMember.objects.create(team=team, slack_user_id="U1")
    DutyRosterEntry.objects.create(team=team, member=member, date=team_today(team))
    assert not check_team(team)


def test_department_duty_uses_department_role_and_parent_calendar():
    team = _team()
    path = IntakePath.objects.create(team=team, name="Ask")
    parent = Zone.objects.create(team=team, intake_path=path, name="Domain", duty_role="parent")
    child = Zone.objects.create(team=team, parent=parent, name="Department", duty_role="child")
    member = DutyMember.objects.create(team=team, slack_user_id="U1")
    DutyRosterEntry.objects.create(team=team, member=member, date=team_today(team), role="child")
    assert not duty_configuration(team, [parent, child])["missing_calendar"]
    DutyRosterEntry.objects.all().delete()
    calendar = DutyCalendar.objects.create(team=team, name="Calendar", calendar_id="cal")
    child.duty_calendar = calendar
    child.save()
    # Runtime selects the parent domain's calendar before resolving the department role.
    assert duty_configuration(team, [parent, child])["missing_calendar"]
    parent.duty_calendar = calendar
    parent.save()
    assert duty_configuration(team, [parent, child])["calendar_configured"]


def test_direct_mirror_counts_its_active_path_calendar():
    team = _team()
    calendar = DutyCalendar.objects.create(team=team, name="Calendar", calendar_id="cal")
    path = IntakePath.objects.create(team=team, name="Ask", outcome_type="mirror", duty_calendar=calendar)
    assert duty_configuration(team, [path])["calendar_configured"]
    calendar.is_active = False
    calendar.save()
    assert duty_configuration(team, [path])["missing_calendar"]


def test_discussion_links_readable_status_and_missing_data(client):
    _login(client)
    team = _team()
    obj = Request.objects.create(team=team, source_channel_id="C_source", source_root_ts="1.1",
                                 source_invocation_ts="1.2", internal_thread_ts="2.1", author_user_id="U1",
                                 question_text="test")
    model_admin = admin.site._registry[Request]
    with override("en"):
        badge = str(model_admin.status_badge(obj))
        assert "Open" in badge
        assert "slack.com/archives/C_source/p12" in str(model_admin.source_discussion(obj))
        assert "slack.com/archives/C_help/p21" in str(model_admin.internal_discussion(obj))
        page = client.get(reverse("admin:core_request_change", args=[obj.pk]))
        assert b"slack.com/archives/C_source/p12" in page.content
        obj.source_channel_id = ""
        obj.internal_thread_ts = ""
        assert "href=" not in str(model_admin.source_discussion(obj))
        assert "href=" not in str(model_admin.internal_discussion(obj))


def test_duty_context_respects_existing_permissions(client):
    user = _login(client, superuser=False)
    team = _team()
    TeamMembership.objects.create(user=user, team=team)
    response = client.get(reverse("admin:duty_page"), {"team": team.pk})
    assert not response.context["can_manage_duty"]
    assert not response.context["can_change_member"]
    user.user_permissions.set(Permission.objects.filter(codename__in=[
        "add_dutyrosterentry", "change_dutyrosterentry", "change_dutymember",
    ]))
    response = client.get(reverse("admin:duty_page"), {"team": team.pk})
    assert response.context["can_manage_duty"]
    assert response.context["can_change_member"]


def test_preview_reads_topics_departments_templates_and_duty_in_batches(client):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from core.models import IntakeTemplate

    _login(client)
    team = _team()
    template = IntakeTemplate.objects.create(team=team, key="duty", text="Ask {duty_mention}")
    member = DutyMember.objects.create(team=team, slack_user_id="UEDITOR")
    DutyRosterEntry.objects.create(team=team, member=member, date=team_today(team), role="editor")
    for i in range(24):
        path = IntakePath.objects.create(team=team, name=f"Path {i:02}")
        if i % 2 == 0:
            parent = Zone.objects.create(team=team, intake_path=path, name=f"Topic {i}")
            Zone.objects.create(team=team, intake_path=path, name=f"Dept {i}", parent=parent, duty_role="editor")
        else:
            path.outcome_type = "duty_ping"
            path.duty_role = "editor"
            path.template = template
            path.save()
    url = reverse("admin:intake_tree")
    with CaptureQueriesContext(connection) as queries:
        response = client.get(url, {"team": team.pk, "tab": "preview"})
    assert response.status_code == 200
    paths = response.context["wizard_preview"]["wizard_paths"]
    assert len(paths) == 24 and paths[0]["rows"][0]["departments"][0].name == "Dept 0"
    assert "UEDITOR" in paths[1]["direct_outcome"]["notification"]
    assert len(queries) <= 22, len(queries)
    DutyMember.objects.filter(pk=member.pk).update(is_active=False)
    preview = client.get(url, {"team": team.pk, "tab": "preview"}).context["wizard_preview"]
    assert "UEDITOR" not in preview["wizard_paths"][1]["direct_outcome"]["notification"]


def test_preview_identifies_destination_for_drafts_roles_and_replacements(client):
    _login(client)
    team = _team(is_active=False, resolution_workflow=True)
    direct = IntakePath.objects.create(team=team, name="Article", duty_role="editor", outcome_type="mirror")
    path = IntakePath.objects.create(team=team, name="Article access")
    topic = Zone.objects.create(team=team, intake_path=path, name="Requests", duty_role="access")
    department = Zone.objects.create(team=team, intake_path=path, parent=topic, name="Special", duty_role="editor")
    person = DutyMember.objects.create(team=team, slack_user_id="UEDITOR", display_name="Даша")
    substitute = DutyMember.objects.create(team=team, slack_user_id="UOTHER", display_name="Настя")
    shift = DutyRosterEntry.objects.create(team=team, member=person, date=team_today(team), role="editor")
    other = _team("other")
    stranger = DutyMember.objects.create(team=other, slack_user_id="UOTHER2", display_name="Посторонний")
    DutyRosterEntry.objects.create(team=other, date=team_today(other), member=stranger, role="editor")
    url = reverse("admin:intake_tree")

    def render():
        return client.get(url, {"team": team.pk, "tab": "preview"}).content.decode()

    html = render()
    assert "C_help" in html and "Посторонний" not in html
    assert f'data-scb-direct-modal-for="{direct.pk}"' in html
    assert f'data-recipient-for="{department.pk}"' in html
    assert html.count("Даша") == 2 and 'data-recipient-role="default"' in html
    shift.member = substitute
    shift.save()
    html = render()
    assert "Даша" not in html and html.count("Настя") == 2
    substitute.is_active = False
    substitute.save()
    assert "Настя" not in render()
    assert not team.is_active


def test_builder_counts_unsure_and_suggests_this_teams_roles_only(client):
    _login(client)
    team = _team(resolution_workflow=True)
    for i in range(10):
        IntakePath.objects.create(team=team, name=f"Request {i}", outcome_type="mirror", duty_role="editor")
    other = _team("foreign")
    IntakePath.objects.create(team=other, name="Request", outcome_type="mirror", duty_role="other_role")
    url = reverse("admin:intake_tree")
    page = client.get(url, {"team": team.pk})
    assert page.context["paths_exceed_radio_limit"]
    html = page.content.decode()
    assert "static_select" not in html and 'list="team-duty-roles"' in html
    assert '<option value="editor">' in html and "other_role" not in html
    team.resolution_workflow = False
    team.save()
    assert not client.get(url, {"team": team.pk}).context["paths_exceed_radio_limit"]
