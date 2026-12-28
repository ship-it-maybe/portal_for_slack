"""Admin contracts for request paths, domains, and outcomes.

The suite covers tenant-scoped tree previews, duty-role suggestions, inherited
department fields, outcome-form behavior, compact tree-building actions,
ordering, deletion, localization, and Slack UI length limits.
"""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Permission, User
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import (
    DutyCalendar,
    DutyMember,
    DutyRosterEntry,
    IntakePath,
    IntakeTemplate,
    Team,
    TeamMembership,
    Zone,
    ZoneOutcomeType,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("action", ["mirror", "suggest"])
def test_new_type_and_action_save_together(action):
    """A long direct type must save its action before title validation, in one POST."""
    user = User.objects.create_superuser("combined", "combined@example.test", "x")
    team = _team()
    client = Client()
    client.force_login(user)
    name = "A direct request type longer than twenty four"
    data = {"team": team.pk, "name": name, "routing_mode": "direct",
            "outcome_type": action, "duty_role": "docs", "is_urgent_flow": "on"}
    if action == "suggest":
        data["new_template_text"] = "Ask HR for help, {user}"
    response = client.post(reverse("admin:intake_tree_add_path"), data)
    assert response.status_code == 302
    path = IntakePath.objects.get(team=team, name=name)
    assert path.outcome_type == action
    assert path.duty_role == "docs"
    assert path.is_urgent_flow
    if action == "suggest":
        assert path.template.text == "Ask HR for help, {user}"


@pytest.mark.parametrize("failure", ["duplicate", "foreign_template", "invalid_action", "long_branch"])
def test_new_type_and_action_rolls_back_every_row(failure):
    """Invalid combined saves cannot leave a type or a newly created template behind."""
    user = User.objects.create_superuser("rollback", "rollback@example.test", "x")
    team = _team()
    other = _team("foreign")
    foreign = _template(other)
    _path(team, name="Existing")
    client = Client()
    client.force_login(user)
    data = {"team": team.pk, "name": "New type", "routing_mode": "direct",
            "outcome_type": "suggest", "new_template_text": "Useful reply"}
    if failure == "duplicate":
        data["name"] = "Existing"
    elif failure == "foreign_template":
        data.pop("new_template_text")
        data["template"] = foreign.pk
    elif failure == "invalid_action":
        data["outcome_type"] = "unknown"
    else:
        data.update(routing_mode="topics", name="A branch name much longer than twenty four")
    before = (IntakePath.objects.count(), IntakeTemplate.objects.count())
    response = client.post(reverse("admin:intake_tree_add_path"), data)
    assert response.status_code == 302
    assert (IntakePath.objects.count(), IntakeTemplate.objects.count()) == before


@pytest.mark.parametrize("locale, action_label, mode_label", [
    ("en", "Perform an action immediately", "Offer topics to choose from"),
    ("ru", "Сразу выполнить действие", "Предложить направления"),
])
def test_new_type_form_explains_both_routes_in_selected_language(locale, action_label, mode_label):
    """A lead can choose the action before naming or saving a new type, in either locale."""
    user = User.objects.create_superuser("labels", "labels@example.test", "x")
    team = _team()
    client = Client()
    client.force_login(user)
    client.cookies["django_language"] = locale
    response = client.get(reverse("admin:intake_tree"), {"team": team.pk})
    assert response.status_code == 200
    body = response.content.decode()
    assert action_label in body and mode_label in body
    form = response.context["add_path_form"]
    assert form["routing_mode"].value() == "direct"
    assert form["outcome_type"].value() == "mirror"


def test_new_type_cannot_create_template_without_template_permission():
    """The combined entry point must keep the reply-template permission boundary."""
    user = User.objects.create_user("limited", password="x", is_staff=True)
    user.user_permissions.add(Permission.objects.get(codename="add_intakepath"))
    team = _team()
    TeamMembership.objects.create(team=team, user=user)
    client = Client()
    client.force_login(user)
    response = client.post(reverse("admin:intake_tree_add_path"), {
        "team": team.pk, "name": "Advice", "routing_mode": "direct", "outcome_type": "suggest",
        "new_template_text": "A reply this lead cannot create",
    })
    assert response.status_code == 302
    assert not team.intake_paths.exists()
    assert not team.intake_templates.exists()


def test_control_schema_has_thirteen_outcomes_after_fourteen_saves(monkeypatch):
    """Ten request forms, an HR reply and a two-topic branch fit into fourteen saves."""
    from unittest.mock import MagicMock
    from bolt.constants import (CREATE_REQUEST_MODAL, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION,
                                INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, INTAKE_ZONE_MODAL,
                                CREATE_URGENT_BLOCK)
    from bolt.handlers import create_request
    from core.services.payload import encode_payload

    user = User.objects.create_superuser("control", "control@example.test", "x")
    team = _team(resolution_workflow=True)
    client = Client()
    client.force_login(user)
    saves = 0
    for index in range(12):
        data = {"team": team.pk, "name": f"Request {index:02}", "description": f"Guidance {index}",
                "routing_mode": "direct", "outcome_type": "mirror", "duty_role": "docs"}
        if index < 6:
            data["is_urgent_flow"] = "on"
        if index == 10:
            data.update(outcome_type="suggest", new_template_text="Ask HR for help")
        elif index == 11:
            data.update(routing_mode="topics")
        response = client.post(reverse("admin:intake_tree_add_path"), data)
        assert response.status_code == 302 and "#path-" in response["Location"]
        saves += 1
    branch = team.intake_paths.get(name="Request 11")
    for index in range(2):
        response = client.post(reverse("admin:intake_tree_add_zone", args=[branch.pk]), {
            "name": f"Direction {index}", "outcome_type": "mirror", "duty_role": "docs",
        })
        assert response.status_code == 302 and "#zone-" in response["Location"]
        saves += 1
    assert saves == 14
    response = client.get(reverse("admin:intake_tree"), {"team": team.pk, "tab": "preview"})
    assert len(response.context["wizard_preview_json"]["paths"]) == 12
    assert sum(len(entry["zones"]) or bool(entry["directOutcome"])
               for entry in response.context["wizard_preview_json"]["paths"]) == 13
    instant = MagicMock()
    monkeypatch.setattr(create_request, "_send_instant_outcome", instant)
    metadata = encode_payload({"team_id": team.pk, "channel": "C_SRC", "thread_ts": "100.1",
                               "invocation_ts": "100.1", "author": "U_AUTHOR", "tail": "Help",
                               "resolution_workflow": True})

    def submit(path, *, zone=None):
        view = {"id": "V1", "private_metadata": metadata, "state": {"values": {
            INTAKE_PATH_BLOCK: {INTAKE_PATH_ACTION: {"selected_option": {"value": str(path.pk)}}}
        }}}
        ack = MagicMock()
        create_request.handle_intake_path_submit(ack, {}, view, MagicMock())
        if zone is None:
            return ack
        zone_view = ack.call_args.kwargs["view"]
        assert zone_view["callback_id"] == INTAKE_ZONE_MODAL
        zone_view["state"] = {"values": {
            INTAKE_ZONE_BLOCK: {INTAKE_ZONE_ACTION: {"selected_option": {"value": str(zone.pk)}}}
        }}
        ack = MagicMock()
        create_request.handle_intake_zone_submit(ack, {}, zone_view, MagicMock())
        return ack

    for path in team.intake_paths.order_by("sort_order"):
        if path == branch:
            for zone in path.zones.order_by("sort_order"):
                assert submit(path, zone=zone).call_args.kwargs["view"]["callback_id"] == CREATE_REQUEST_MODAL
        elif path.outcome_type == "suggest":
            submit(path)
            assert instant.call_args.args[3] == path
        else:
            view = submit(path).call_args.kwargs["view"]
            assert view["callback_id"] == CREATE_REQUEST_MODAL
            urgent = next(block for block in view["blocks"] if block.get("block_id") == CREATE_URGENT_BLOCK)
            assert bool(urgent["element"].get("initial_options")) == path.is_urgent_flow
    assert instant.call_count == 1


def _team(trigger="qa", **kw):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t", **kw
    )


def _path(team, name="Сообщить о проблеме", **kw):
    return IntakePath.objects.create(team=team, name=name, **kw)


def _template(team, key="tmpl", text="see {channel_link}", **kw):
    return IntakeTemplate.objects.create(team=team, key=key, text=text, **kw)


def _zone(team, name="Баг", **kw):
    return Zone.objects.create(team=team, name=name, **kw)


def _staff_with_all_perms(username: str) -> User:
    """Grant permissions separately so tenant tests isolate row-level scoping."""
    u = User.objects.create_user(username, password="x", is_staff=True)
    u.user_permissions.set(Permission.objects.all())
    return u


def test_tree_reuses_choices_only_within_the_selected_teams_page():
    lead = _staff_with_all_perms("lead")
    team = _team()
    other = _team("other")
    for current in [team, other]:
        TeamMembership.objects.create(team=current, user=lead)
        _template(current, text=f"reply-for-{current.trigger}")
        DutyCalendar.objects.create(team=current, name=f"calendar-for-{current.trigger}", calendar_id="calendar")
        _path(current, name="Тема", outcome_type="mirror", duty_role="lead")
    client = Client()
    client.force_login(lead)
    url = reverse("admin:intake_tree")

    def load_page(current):
        with CaptureQueriesContext(connection) as queries:
            response = client.get(url, {"team": current.id})
            assert response.status_code == 200
            body = response.content.decode()
        return body, len(queries)

    load_page(team)  # warm the permission and translation caches
    small, baseline = load_page(team)
    assert "reply-for-qa" in small and "calendar-for-qa" in small
    assert "reply-for-other" not in small and "calendar-for-other" not in small
    for i in range(23):
        _path(team, name=f"Тема {i}", outcome_type="mirror", duty_role="lead")
    large, expanded = load_page(team)
    assert "Тема 22" in large
    assert large.count("calendar-for-qa") > small.count("calendar-for-qa")
    assert expanded <= baseline + 4

    other_page, _ = load_page(other)
    assert "reply-for-other" in other_page and "calendar-for-other" in other_page
    assert "reply-for-qa" not in other_page and "calendar-for-qa" not in other_page
    DutyCalendar.objects.filter(team=team).update(name="fresh-calendar")
    updated, _ = load_page(team)
    assert "fresh-calendar" in updated and "calendar-for-qa" not in updated


def test_intake_tree_shows_path_and_zone_with_outcome_details():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Сообщить о проблеме")
    _zone(
        team, name="SOS", intake_path=path,
        outcome_type=ZoneOutcomeType.DUTY_PING, duty_role="sos",
    )

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Сообщить о проблеме" in body
    assert "SOS" in body
    assert "sos" in body  # The row metadata includes duty_role.


def test_intake_tree_flags_zone_missing_duty_role():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    # Direct object creation bypasses full_clean, allowing inconsistent legacy
    # data that the admin form would reject.
    _zone(team, name="Без роли", intake_path=path, outcome_type=ZoneOutcomeType.DUTY_PING)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "Без роли" in body
    assert '<div class="it-zone__problem">' in body
    assert "Укажите роль дежурного для действия «Позвать дежурного»." in body


def test_intake_tree_ok_zone_has_no_problem_marker():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    _zone(
        team, name="С ролью", intake_path=path,
        outcome_type=ZoneOutcomeType.DUTY_PING, duty_role="sos",
    )

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert '<div class="it-zone__problem">' not in body


def test_intake_tree_shows_empty_path_note():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    _path(team, name="Пустой путь")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "Пустой путь" in body
    assert "доменов на этом пути пока нет" in body.lower()


def test_intake_tree_shows_orphan_zones_without_path():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    _zone(team, name="Легаси-домен")  # Legacy flat flow without intake_path.

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "Легаси-домен" in body


def test_intake_tree_scoped_to_own_team():
    lead = User.objects.create_user("lead", password="x", is_staff=True)
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    own_path = _path(own_team, name="Свой путь")
    _zone(own_team, name="Свой домен", intake_path=own_path)
    other_path = _path(other_team, name="Чужой путь")
    _zone(other_team, name="Чужой домен", intake_path=other_path)

    c = Client()
    c.force_login(lead)
    # Without a team query, default to the lead first accessible team.
    resp = c.get(reverse("admin:intake_tree"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Свой путь" in body
    assert "Чужой путь" not in body

    # Reject a team filter outside the teams available to the current user.
    resp = c.get(reverse("admin:intake_tree"), {"team": other_team.id})
    body = resp.content.decode("utf-8")
    assert "Чужой путь" not in body


def test_intake_tree_requires_staff_login():
    c = Client()
    resp = c.get(reverse("admin:intake_tree"))
    assert resp.status_code in (301, 302)


def test_zone_change_form_shows_duty_role_datalist_with_existing_roles():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    member = DutyMember.objects.create(team=team, slack_user_id="U1", display_name="Аня")
    DutyRosterEntry.objects.create(team=team, date="2026-07-11", role="sos", member=member)
    zone = _zone(team, name="SOS", outcome_type=ZoneOutcomeType.DUTY_PING, duty_role="sos")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[zone.pk]))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert '<datalist id="zone-duty-role-list">' in body
    assert '<option value="sos">' in body
    assert 'list="zone-duty-role-list"' in body


def test_zone_duty_role_datalist_excludes_other_team_roles():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team, other_team = _team("aa"), _team("bb")
    member = DutyMember.objects.create(team=team, slack_user_id="U1", display_name="Аня")
    DutyRosterEntry.objects.create(team=team, date="2026-07-11", role="sos", member=member)
    other_member = DutyMember.objects.create(
        team=other_team, slack_user_id="U2", display_name="Боря"
    )
    DutyRosterEntry.objects.create(
        team=other_team, date="2026-07-11", role="foreign-role", member=other_member
    )
    zone = _zone(team, name="SOS", outcome_type=ZoneOutcomeType.DUTY_PING, duty_role="sos")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[zone.pk]))
    body = resp.content.decode("utf-8")
    assert '<option value="sos">' in body
    assert "foreign-role" not in body


def test_zone_add_form_shows_duty_role_datalist_without_object():
    # The add form has no object yet; role suggestions must still render safely.
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    member = DutyMember.objects.create(team=team, slack_user_id="U1", display_name="Аня")
    DutyRosterEntry.objects.create(team=team, date="2026-07-11", role="sos", member=member)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_add"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert '<datalist id="zone-duty-role-list">' in body
    assert '<option value="sos">' in body


def test_zone_change_form_groups_duty_role_and_calendar_under_duty_officer():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    zone = _zone(team)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[zone.pk]))
    body = resp.content.decode("utf-8")

    assert '<h2 id="fieldset-0-1-heading" class="fieldset-heading">Дежурный</h2>' in body
    duty_officer_start = body.index('fieldset-0-1-heading')
    outcome_start = body.index('fieldset-0-2-heading')
    role_pos = body.index('field-duty_role')
    calendar_pos = body.index('field-duty_calendar')
    # Place the primary roster role before the route calendar in one fieldset.
    assert duty_officer_start < role_pos < calendar_pos < outcome_start


def test_zone_change_form_explains_shared_and_daily_calendars():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    zone = _zone(team)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[zone.pk]))
    body = resp.content.decode("utf-8")
    assert 'for="id_duty_calendar">Календарь дежурств:' in body
    assert 'id="id_duty_calendar_helptext"' in body
    assert "Без общей роли бот проверит календарь, если в графике никого нет." in body
    assert "Если у календаря есть общая роль, бот позовёт всех, кто сейчас на смене по этой роли." in body


def test_zone_change_form_hides_duty_calendar_for_otdel():
    """Hide the route calendar when editing a department.

    Departments route duty through their roster role; the calendar belongs to
    the parent domain. The duty role remains editable.
    """
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    domain = _zone(team, name="Домен")
    otdel = _zone(team, name="Отдел", parent=domain)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[otdel.pk]))
    body = resp.content.decode("utf-8")

    assert 'field-duty_role' in body
    assert 'field-duty_calendar' not in body


def test_zone_change_form_keeps_duty_calendar_for_domain():
    """Keep the route calendar visible for a top-level domain."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    domain = _zone(team, name="Домен")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[domain.pk]))
    body = resp.content.decode("utf-8")

    assert 'field-duty_role' in body
    assert 'field-duty_calendar' in body


def test_zone_change_form_hides_intake_path_for_otdel():
    """Hide the inherited intake_path field when editing a department.

    Departments inherit their request type from the parent domain; exposing the
    field as an independent select permits invalid mismatches.
    """
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    domain = _zone(team, name="Домен", intake_path=path, outcome_type=ZoneOutcomeType.MIRROR, target_channel_id="C1")
    otdel = _zone(team, name="Почта", parent=domain, duty_role="mail_lead")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[otdel.pk]))
    body = resp.content.decode("utf-8")

    assert "field-intake_path" not in body


def test_zone_change_form_keeps_intake_path_for_domain():
    """Keep intake_path editable for a top-level domain."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    domain = _zone(team, name="Домен")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[domain.pk]))
    body = resp.content.decode("utf-8")

    assert "field-intake_path" in body


def test_zone_change_form_shows_parent_readonly_for_otdel():
    """Show the inherited parent as read-only context for a department."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    domain = _zone(team, name="Домен", intake_path=path, outcome_type=ZoneOutcomeType.MIRROR, target_channel_id="C1")
    otdel = _zone(team, name="Почта", parent=domain, duty_role="mail_lead")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[otdel.pk]))
    body = resp.content.decode("utf-8")

    assert "field-parent" in body
    assert "Домен" in body


def test_zone_change_form_omits_parent_row_for_domain():
    """Omit the parent summary for a top-level domain."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    domain = _zone(team, name="Домен")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[domain.pk]))
    body = resp.content.decode("utf-8")

    assert "field-parent" not in body


def test_zone_admin_form_inherits_intake_path_for_department_on_save():
    """Repair an inherited intake_path while saving a legacy department.

    The admin form omits the inherited field and restores it from the parent
    before model validation, so existing inconsistent data can be saved safely.
    """
    from django.contrib.admin.sites import site as admin_site
    from django.test import RequestFactory
    from django.urls import resolve

    from core.admin import ZoneModelAdmin

    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    domain = _zone(team, name="Домен", intake_path=path, outcome_type=ZoneOutcomeType.MIRROR, target_channel_id="C1")
    # Legacy inconsistent data has no inherited intake_path on the department.
    otdel = Zone.objects.create(
        team=team, name="Почта", parent=domain, intake_path=None,
        outcome_type="", duty_role="mail_lead",
    )

    change_url = reverse("admin:core_zone_change", args=[otdel.pk])
    request = RequestFactory().get(change_url)
    request.user = su
    # Supply resolver_match.object_id explicitly, matching a real admin change
    # request that RequestFactory does not resolve itself.
    request.resolver_match = resolve(change_url)
    model_admin = ZoneModelAdmin(Zone, admin_site)
    FormClass = model_admin.get_form(request, otdel, change=True)

    # Exclude the inherited field from the form rather than hiding it visually.
    assert "intake_path" not in FormClass.base_fields
    assert "parent" not in FormClass.base_fields  # readonly

    form = FormClass(
        data={
            "team": team.id,
            "name": "Почта",
            "description": "",
            "sort_order": 0,
            "is_active": "on",
            "duty_role": "mail_lead",
            "outcome_type": ZoneOutcomeType.MIRROR,
            "target_channel_id": "",
        },
        instance=otdel,
    )
    assert form.is_valid(), form.errors
    saved = form.save()
    assert saved.intake_path_id == path.id


def test_zone_add_form_shows_duty_calendar_when_no_object_yet():
    """Show intake_path on an add form before a parent domain is known."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_add") + f"?team={team.id}")
    body = resp.content.decode("utf-8")

    assert 'field-duty_calendar' in body


def test_zone_change_form_outcome_fieldset_description_is_one_line():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    zone = _zone(team)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[zone.pk]))
    body = resp.content.decode("utf-8")
    assert '<h2 id="fieldset-0-2-heading" class="fieldset-heading">Действие бота</h2>' in body
    # Use one concise description instead of repeating every outcome requirement.
    assert "Заполните поля выбранного действия бота." in body
    assert "«Ссылка-заглушка» нужен целевой канал" not in body


def test_zone_change_form_embeds_outcome_visibility_script_matching_clean_rules():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    zone = _zone(team)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[zone.pk]))
    body = resp.content.decode("utf-8")
    # Match the outcome validation rules: links need channel and template, duty
    # pings need role and template, suggestions need a template, and mirrored
    # paths keep duty_role visible for duty resolution.
    assert "id_outcome_type" in body
    assert (
        "'mirror':['duty_role'],"
        "'stub_link':['target_channel_id','template'],"
        "'duty_ping':['duty_role','template'],"
        "'suggest':['template']" in body
    )


def test_zone_change_form_keeps_all_outcome_fields_in_dom_without_js():
    """Keep every outcome field in the DOM when JavaScript is unavailable.

    JavaScript changes only CSS visibility; server validation still rejects
    incompatible combinations.
    """
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    # Mirror outcomes show only duty_role; channel and template stay hidden.
    zone = _zone(team, outcome_type=ZoneOutcomeType.MIRROR)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_change", args=[zone.pk]))
    body = resp.content.decode("utf-8")
    assert 'id="id_target_channel_id"' in body
    assert 'id="id_duty_role"' in body
    assert 'id="id_template"' in body
    # Each field ID appears once rather than being duplicated across fieldsets.
    assert body.count('id="id_duty_role"') == 1


def test_intake_tree_flags_path_with_more_than_ten_zones():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Большой путь")
    for i in range(11):
        _zone(team, name=f"Домен {i}", intake_path=path, sort_order=i)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "выпадающим списком" in body


def test_intake_tree_does_not_flag_path_with_ten_or_fewer_zones():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Небольшой путь")
    for i in range(10):
        _zone(team, name=f"Домен {i}", intake_path=path, sort_order=i)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "выпадающим списком" not in body


def test_intake_tree_ignores_inactive_zones_for_radio_limit():
    """Count active domains only when deciding whether radio buttons overflow."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Путь с неактивными")
    for i in range(9):
        _zone(team, name=f"Активный {i}", intake_path=path, sort_order=i)
    for i in range(2):
        _zone(team, name=f"Неактивный {i}", intake_path=path, sort_order=i, is_active=False)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "выпадающим списком" not in body


def test_intake_tree_flags_team_with_more_than_ten_active_paths():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    for i in range(11):
        _path(team, name=f"Путь {i}", sort_order=i)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "Slack покажет выпадающий список" in body


def test_intake_tree_does_not_flag_team_with_ten_or_fewer_paths():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    for i in range(10):
        _path(team, name=f"Путь {i}", sort_order=i)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "Slack покажет выпадающий список" not in body


def test_intake_tree_shows_empty_state_cta_when_no_paths():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "Create first request type" in body or "первый тип обращения" in body.lower()
    # The schema-import action is a real link rather than a placeholder.
    assert "coming soon" not in body.lower()
    assert reverse("admin:intake_schema_import") in body


def test_intake_tree_add_path_creates_path_and_redirects_to_anchor():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_add_path"),
        {"team": team.id, "name": "Вопрос/консультация", "description": "О чём угодно"},
    )
    assert resp.status_code == 302
    path = IntakePath.objects.get(team=team, name="Вопрос/консультация")
    assert path.description == "О чём угодно"
    assert path.is_urgent_flow is False
    assert f"#path-{path.pk}" in resp["Location"]

    tree = c.get(reverse("admin:intake_tree"), {"team": team.id})
    assert "Вопрос/консультация" in tree.content.decode("utf-8")


def test_intake_tree_add_path_sets_incrementing_sort_order():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    _path(team, name="Первый", sort_order=5)

    c = Client()
    c.force_login(su)
    c.post(
        reverse("admin:intake_tree_add_path"),
        {"team": team.id, "name": "Второй", "description": ""},
    )
    new_path = IntakePath.objects.get(team=team, name="Второй")
    assert new_path.sort_order == 6


def test_intake_tree_add_path_rejects_duplicate_name_with_message():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    _path(team, name="Уже есть")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_add_path"),
        {"team": team.id, "name": "Уже есть", "description": ""},
        follow=True,
    )
    assert IntakePath.objects.filter(team=team, name="Уже есть").count() == 1
    messages = [str(m) for m in resp.context["messages"]]
    assert any("Уже есть" in m or "already exists" in m.lower() for m in messages)


def test_intake_tree_add_path_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_add_path"),
        {"team": other_team.id, "name": "Чужой тип", "description": ""},
    )
    assert resp.status_code == 404
    assert not IntakePath.objects.filter(team=other_team, name="Чужой тип").exists()


def test_intake_tree_add_path_requires_post():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree_add_path"))
    assert resp.status_code == 405


def test_intake_tree_toggle_path_flips_active_flag():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, is_active=True)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:intake_tree_toggle_path", args=[path.pk]))
    assert resp.status_code == 302
    path.refresh_from_db()
    assert path.is_active is False

    c.post(reverse("admin:intake_tree_toggle_path", args=[path.pk]))
    path.refresh_from_db()
    assert path.is_active is True


def test_intake_tree_toggle_path_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_path = _path(other_team, is_active=True)

    c = Client()
    c.force_login(lead)
    resp = c.post(reverse("admin:intake_tree_toggle_path", args=[other_path.pk]))
    assert resp.status_code == 404
    other_path.refresh_from_db()
    assert other_path.is_active is True


def test_intake_tree_toggle_urgent_flow_flips_flag():
    """Toggle an urgent request path directly from its action row."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, is_urgent_flow=False)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:intake_tree_toggle_urgent_flow", args=[path.pk]))
    assert resp.status_code == 302
    path.refresh_from_db()
    assert path.is_urgent_flow is True

    resp = c.post(reverse("admin:intake_tree_toggle_urgent_flow", args=[path.pk]))
    path.refresh_from_db()
    assert path.is_urgent_flow is False


def test_intake_tree_toggle_urgent_flow_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_path = _path(other_team, is_urgent_flow=False)

    c = Client()
    c.force_login(lead)
    resp = c.post(reverse("admin:intake_tree_toggle_urgent_flow", args=[other_path.pk]))
    assert resp.status_code == 404
    other_path.refresh_from_db()
    assert other_path.is_urgent_flow is False


def test_intake_tree_renders_urgent_flow_toggle_button():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, is_urgent_flow=False)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert reverse("admin:intake_tree_toggle_urgent_flow", args=[path.pk]) in body


def test_intake_tree_add_zone_creates_zone_with_default_outcome():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_add_zone", args=[path.pk]),
        {
            "name": "Метрики",
            "description": "Отчёты, доступы, дашборды",
            "outcome_type": ZoneOutcomeType.MIRROR,
            "target_channel_id": "",
            "duty_role": "",
        },
    )
    assert resp.status_code == 302
    zone = Zone.objects.get(team=team, name="Метрики")
    assert zone.intake_path_id == path.pk
    assert zone.description == "Отчёты, доступы, дашборды"
    assert zone.outcome_type == ZoneOutcomeType.MIRROR
    assert f"#zone-{zone.pk}" in resp["Location"]

    tree = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = tree.content.decode("utf-8")
    assert "Метрики" in body
    assert "Отчёты, доступы, дашборды" in body


def test_intake_tree_add_zone_with_new_template_text_creates_template():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_add_zone", args=[path.pk]),
        {
            "name": "Подборка ссылок",
            "outcome_type": ZoneOutcomeType.SUGGEST,
            "target_channel_id": "",
            "duty_role": "",
            "new_template_text": "See {channel_link} for details",
        },
    )
    assert resp.status_code == 302
    zone = Zone.objects.get(team=team, name="Подборка ссылок")
    assert zone.template is not None
    assert zone.template.text == "See {channel_link} for details"
    assert zone.template.team_id == team.id
    # Generate the template key from the transliterated zone name, using the
    # generic fallback only when transliteration is empty.
    assert zone.template.key


def test_intake_tree_add_zone_allows_same_domain_name_in_another_path():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    first_path = _path(team, name="Первый тип")
    second_path = _path(team, name="Второй тип")
    _zone(team, name="Операционное управление", intake_path=first_path)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_add_zone", args=[second_path.pk]),
        {
            "name": "Операционное управление",
            "description": "Смотри в конфлю",
            "outcome_type": ZoneOutcomeType.SUGGEST,
            "target_channel_id": "",
            "duty_role": "",
            "new_template_text": "Смотри в конфлю: https://example.com/wiki/helpdesk",
        },
    )

    assert resp.status_code == 302
    zones = list(
        Zone.objects.filter(team=team, name="Операционное управление")
        .select_related("template", "intake_path")
        .order_by("intake_path_id")
    )
    assert len(zones) == 2
    second_zone = next(z for z in zones if z.intake_path_id == second_path.id)
    assert second_zone.description == "Смотри в конфлю"
    assert second_zone.template is not None
    assert second_zone.template.text == "Смотри в конфлю: https://example.com/wiki/helpdesk"
    assert f"#zone-{second_zone.pk}" in resp["Location"]


def test_intake_tree_add_zone_rejects_both_existing_and_new_template():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    template = _template(team)
    template_count_before = IntakeTemplate.objects.count()

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_add_zone", args=[path.pk]),
        {
            "name": "Конфликт",
            "outcome_type": ZoneOutcomeType.SUGGEST,
            "target_channel_id": "",
            "duty_role": "",
            "template": template.pk,
            "new_template_text": "some text",
        },
        follow=True,
    )
    assert not Zone.objects.filter(team=team, name="Конфликт").exists()
    assert IntakeTemplate.objects.count() == template_count_before
    messages = [str(m) for m in resp.context["messages"]]
    assert any("not both" in m.lower() or "не оба" in m.lower() or "оба" in m.lower() for m in messages)


def test_intake_tree_add_zone_invalid_outcome_rolls_back_new_template():
    """Roll back a newly created template when zone validation fails."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    template_count_before = IntakeTemplate.objects.count()

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_add_zone", args=[path.pk]),
        {
            "name": "Без роли",
            "outcome_type": ZoneOutcomeType.DUTY_PING,
            "target_channel_id": "",
            "duty_role": "",
            "new_template_text": "unused text — outcome doesn't need a template",
        },
        follow=True,
    )
    assert not Zone.objects.filter(team=team, name="Без роли").exists()
    assert IntakeTemplate.objects.count() == template_count_before
    messages = [str(m) for m in resp.context["messages"]]
    assert any("duty" in m.lower() or "дежур" in m.lower() for m in messages)


def test_intake_tree_add_zone_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_path = _path(other_team)

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_add_zone", args=[other_path.pk]),
        {"name": "Чужой домен", "outcome_type": ZoneOutcomeType.MIRROR, "target_channel_id": "", "duty_role": ""},
    )
    assert resp.status_code == 404
    assert not Zone.objects.filter(team=other_team, name="Чужой домен").exists()


def test_intake_tree_toggle_zone_flips_active_flag():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    zone = _zone(team, intake_path=path, is_active=True)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:intake_tree_toggle_zone", args=[zone.pk]))
    assert resp.status_code == 302
    zone.refresh_from_db()
    assert zone.is_active is False


def test_intake_tree_toggle_zone_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_zone = _zone(other_team, is_active=True)

    c = Client()
    c.force_login(lead)
    resp = c.post(reverse("admin:intake_tree_toggle_zone", args=[other_zone.pk]))
    assert resp.status_code == 404
    other_zone.refresh_from_db()
    assert other_zone.is_active is True


def test_intake_tree_edit_zone_outcome_updates_outcome_only():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    zone = _zone(team, name="Оставить имя", intake_path=path, outcome_type=ZoneOutcomeType.MIRROR)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_edit_zone_outcome", args=[zone.pk]),
        {
            "outcome_type": ZoneOutcomeType.DUTY_PING,
            "target_channel_id": "",
            "duty_role": "sos",
        },
    )
    assert resp.status_code == 302
    zone.refresh_from_db()
    assert zone.outcome_type == ZoneOutcomeType.DUTY_PING
    assert zone.duty_role == "sos"
    assert zone.name == "Оставить имя"  # Outcome editing preserves the name.


def test_intake_tree_edit_zone_outcome_rejects_invalid_change():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    zone = _zone(team, intake_path=path, outcome_type=ZoneOutcomeType.MIRROR)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_edit_zone_outcome", args=[zone.pk]),
        {"outcome_type": ZoneOutcomeType.DUTY_PING, "target_channel_id": "", "duty_role": ""},
        follow=True,
    )
    zone.refresh_from_db()
    assert zone.outcome_type == ZoneOutcomeType.MIRROR  # Unchanged.
    messages = [str(m) for m in resp.context["messages"]]
    assert any("duty" in m.lower() or "дежур" in m.lower() for m in messages)


def test_intake_tree_edit_zone_outcome_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_zone = _zone(other_team, outcome_type=ZoneOutcomeType.MIRROR)

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_edit_zone_outcome", args=[other_zone.pk]),
        {"outcome_type": ZoneOutcomeType.DUTY_PING, "target_channel_id": "", "duty_role": "sos"},
    )
    assert resp.status_code == 404
    other_zone.refresh_from_db()
    assert other_zone.outcome_type == ZoneOutcomeType.MIRROR


def test_intake_tree_edit_zone_outcome_updates_duty_calendar_fallback():
    """Edit a domain fallback calendar directly in the outcome mini form."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    calendar = DutyCalendar.objects.create(team=team, name="Основной", calendar_id="c@x")
    zone = _zone(team, intake_path=path, outcome_type=ZoneOutcomeType.MIRROR)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_edit_zone_outcome", args=[zone.pk]),
        {
            "outcome_type": ZoneOutcomeType.MIRROR,
            "target_channel_id": "",
            "duty_role": "",
            "duty_calendar": calendar.pk,
        },
    )
    assert resp.status_code == 302
    zone.refresh_from_db()
    assert zone.duty_calendar_id == calendar.pk


def test_intake_tree_edit_zone_outcome_duty_calendar_scoped_to_own_team():
    """Reject a calendar from another team through the submitted mini form."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team, other_team = _team("aa"), _team("bb")
    path = _path(team)
    other_calendar = DutyCalendar.objects.create(
        team=other_team, name="Чужой", calendar_id="c@y"
    )
    zone = _zone(team, intake_path=path, outcome_type=ZoneOutcomeType.MIRROR)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_edit_zone_outcome", args=[zone.pk]),
        {
            "outcome_type": ZoneOutcomeType.MIRROR,
            "target_channel_id": "",
            "duty_role": "",
            "duty_calendar": other_calendar.pk,
        },
        follow=True,
    )
    zone.refresh_from_db()
    assert zone.duty_calendar_id is None
    messages = [str(m) for m in resp.context["messages"]]
    assert any(messages)


def test_intake_tree_renders_quick_action_forms_and_full_edit_links():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Путь с формами")
    zone = _zone(team, name="Домен с формами", intake_path=path)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert reverse("admin:intake_tree_add_path") in body
    assert reverse("admin:intake_tree_add_zone", args=[path.pk]) in body
    assert reverse("admin:intake_tree_toggle_path", args=[path.pk]) in body
    assert reverse("admin:intake_tree_toggle_zone", args=[zone.pk]) in body
    assert reverse("admin:intake_tree_edit_zone_outcome", args=[zone.pk]) in body
    assert (
        reverse("admin:core_intakepath_change", args=[path.pk])
        + f"?return_to_tree=1&amp;tree_team={team.id}&amp;tree_anchor=path-{path.pk}"
    ) in body
    assert (
        reverse("admin:core_zone_change", args=[zone.pk])
        + f"?return_to_tree=1&amp;tree_team={team.id}&amp;tree_anchor=zone-{zone.pk}"
    ) in body


def test_intake_path_full_edit_save_from_tree_returns_to_tree():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Старый путь", description="Старое описание")

    c = Client()
    c.force_login(su)
    url = (
        reverse("admin:core_intakepath_change", args=[path.pk])
        + f"?return_to_tree=1&tree_team={team.id}&tree_anchor=path-{path.pk}"
    )
    resp = c.post(
        url,
        {
            "team": team.id,
            "name": "Новый путь",
            "description": "Новое описание",
            "sort_order": path.sort_order,
            "is_active": "on",
            "_save": "Save",
        },
    )

    assert resp.status_code == 302
    assert resp["Location"] == reverse("admin:intake_tree") + f"?team={team.id}#path-{path.pk}"
    path.refresh_from_db()
    assert path.name == "Новый путь"


def test_zone_full_edit_save_from_tree_returns_to_tree():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    zone = _zone(
        team,
        name="Старый домен",
        description="Старое описание",
        intake_path=path,
        outcome_type=ZoneOutcomeType.MIRROR,
        duty_role="lead",
    )

    c = Client()
    c.force_login(su)
    url = (
        reverse("admin:core_zone_change", args=[zone.pk])
        + f"?return_to_tree=1&tree_team={team.id}&tree_anchor=zone-{zone.pk}"
    )
    resp = c.post(
        url,
        {
            "team": team.id,
            "name": "Новый домен",
            "description": "Новое описание",
            "intake_path": path.id,
            "sort_order": zone.sort_order,
            "is_active": "on",
            "duty_role": "lead",
            "duty_calendar": "",
            "outcome_type": ZoneOutcomeType.MIRROR,
            "target_channel_id": "",
            "template": "",
            "_save": "Save",
        },
    )

    assert resp.status_code == 302
    assert resp["Location"] == reverse("admin:intake_tree") + f"?team={team.id}#zone-{zone.pk}"
    zone.refresh_from_db()
    assert zone.name == "Новый домен"


def test_intake_path_plain_add_save_lands_on_saved_object_not_changelist():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:core_intakepath_add"),
        {
            "team": team.id,
            "name": "Новый тип",
            "description": "",
            "sort_order": 0,
            "is_active": "on",
            "_save": "Save",
        },
    )

    assert resp.status_code == 302
    new_path = IntakePath.objects.get(team=team, name="Новый тип")
    assert resp["Location"] == reverse("admin:core_intakepath_change", args=[new_path.pk])


def test_intake_path_plain_change_save_stays_on_same_object_not_changelist():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Старый путь")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:core_intakepath_change", args=[path.pk]),
        {
            "team": team.id,
            "name": "Переименованный путь",
            "description": "",
            "sort_order": path.sort_order,
            "is_active": "on",
            "_save": "Save",
        },
    )

    assert resp.status_code == 302
    assert resp["Location"] == reverse("admin:core_intakepath_change", args=[path.pk])
    path.refresh_from_db()
    assert path.name == "Переименованный путь"


def test_zone_plain_add_save_lands_on_saved_object_not_changelist():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:core_zone_add"),
        {
            "team": team.id,
            "name": "Новый домен",
            "description": "",
            "sort_order": 0,
            "is_active": "on",
            "duty_role": "",
            "duty_calendar": "",
            "outcome_type": ZoneOutcomeType.MIRROR,
            "target_channel_id": "",
            "template": "",
            "_save": "Save",
        },
    )

    assert resp.status_code == 302
    new_zone = Zone.objects.get(team=team, name="Новый домен")
    assert resp["Location"] == reverse("admin:core_zone_change", args=[new_zone.pk])


def test_intake_path_add_another_still_goes_to_fresh_add_form():
    """Preserve explicit add-another and save-as-new actions.

    Default to continue-editing only when the user chose no alternate save mode.
    """
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:core_intakepath_add"),
        {
            "team": team.id,
            "name": "Ещё один тип",
            "description": "",
            "sort_order": 0,
            "is_active": "on",
            "_addanother": "Save and add another",
        },
    )

    assert resp.status_code == 302
    assert resp["Location"] == reverse("admin:core_intakepath_add")


def test_intake_tree_inactive_cards_show_delete_link():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Неактивный путь", is_active=False)
    zone = _zone(team, name="Неактивный домен", intake_path=path, is_active=False)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")

    assert reverse("admin:core_intakepath_delete", args=[path.pk]) in body
    assert reverse("admin:core_zone_delete", args=[zone.pk]) in body


def test_intake_tree_active_cards_have_no_delete_link():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Активный путь", is_active=True)
    zone = _zone(team, name="Активный домен", intake_path=path, is_active=True)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")

    assert reverse("admin:core_intakepath_delete", args=[path.pk]) not in body
    assert reverse("admin:core_zone_delete", args=[zone.pk]) not in body


def test_intake_tree_orphan_zone_inactive_shows_delete_link():
    """Render legacy domains without a path in a dedicated matching section."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    zone = _zone(team, name="Сирота", is_active=False)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert reverse("admin:core_zone_delete", args=[zone.pk]) in body


def test_intake_tree_delete_link_reaches_confirmation_and_removes_object():
    """Use the standard admin confirmation flow to delete an inactive item."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    zone = _zone(team, name="Удаляемый домен", is_active=False)

    c = Client()
    c.force_login(su)
    confirm = c.get(reverse("admin:core_zone_delete", args=[zone.pk]))
    assert confirm.status_code == 200

    resp = c.post(reverse("admin:core_zone_delete", args=[zone.pk]), {"post": "yes"})
    assert resp.status_code == 302
    assert not Zone.objects.filter(pk=zone.pk).exists()


def test_intake_tree_add_path_mini_form_name_has_examples_in_placeholder_not_help_text():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    _path(team, name="Путь")  # A non-empty tree places the add form at the bottom.

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert 'placeholder="например, «Вопрос / консультация», «Сообщить о проблеме»"' in body
    # Keep help text concise and place examples in the field placeholder.
    assert "Название типа обращения на первом шаге в Slack." in body
    assert "Примеры из жизни" not in body


def test_intake_tree_helptext_css_targets_real_django_class():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    _path(team, name="Путь")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    # Verify both the real Django helptext class and the CSS rule that styles it.
    from pathlib import Path
    from django.contrib.staticfiles import finders

    assert "scb/scb-theme.css" in body
    theme_path = finders.find("scb/scb-theme.css")
    assert theme_path is not None
    theme = Path(theme_path).read_text(encoding="utf-8")
    assert ".it-mini__form .helptext { display: block;" in theme
    assert 'class="helptext" id="add-path-name_helptext"' in body


def test_intake_tree_new_template_text_hint_is_short_with_placeholder_example():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Путь")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert 'placeholder="например, Загляните сюда: {channel_link}"' in body
    assert "Создаёт шаблон ответа с ключом из названия направления." in body
    assert reverse("admin:intake_tree_add_zone", args=[path.pk]) in body


def test_intake_tree_move_path_down_swaps_with_next_sibling():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    first = _path(team, name="Первый", sort_order=0)
    second = _path(team, name="Второй", sort_order=1)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:intake_tree_move_path", args=[first.pk, "down"]))
    assert resp.status_code == 302
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.sort_order > second.sort_order


def test_intake_tree_move_path_up_swaps_with_previous_sibling():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    first = _path(team, name="Первый", sort_order=0)
    second = _path(team, name="Второй", sort_order=1)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:intake_tree_move_path", args=[second.pk, "up"]))
    assert resp.status_code == 302
    first.refresh_from_db()
    second.refresh_from_db()
    assert second.sort_order < first.sort_order


def test_intake_tree_move_path_at_top_edge_is_a_noop_with_info_message():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    first = _path(team, name="Первый", sort_order=0)
    _path(team, name="Второй", sort_order=1)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_move_path", args=[first.pk, "up"]), follow=True
    )
    first.refresh_from_db()
    assert first.sort_order == 0
    messages_text = [str(m) for m in resp.context["messages"]]
    assert any("edge" in m.lower() or "кра" in m.lower() for m in messages_text)


def test_intake_tree_move_path_handles_equal_legacy_sort_orders():
    """Renumber equal default sort values so moving an item changes the order."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    first = _path(team, name="А", sort_order=0)
    second = _path(team, name="Б", sort_order=0)

    c = Client()
    c.force_login(su)
    c.post(reverse("admin:intake_tree_move_path", args=[first.pk, "down"]))
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.sort_order > second.sort_order


def test_intake_tree_move_path_rejects_invalid_direction():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:intake_tree_move_path", args=[path.pk, "sideways"]))
    assert resp.status_code == 404


def test_intake_tree_move_path_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_path = _path(other_team, sort_order=0)
    _path(other_team, name="Сосед", sort_order=1)

    c = Client()
    c.force_login(lead)
    resp = c.post(reverse("admin:intake_tree_move_path", args=[other_path.pk, "down"]))
    assert resp.status_code == 404
    other_path.refresh_from_db()
    assert other_path.sort_order == 0


def test_intake_tree_move_zone_down_swaps_within_same_path():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    first = _zone(team, name="Первый", intake_path=path, sort_order=0)
    second = _zone(team, name="Второй", intake_path=path, sort_order=1)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:intake_tree_move_zone", args=[first.pk, "down"]))
    assert resp.status_code == 302
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.sort_order > second.sort_order


def test_intake_tree_move_zone_does_not_cross_into_a_different_path():
    """Move domains only within their own request-type group."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path_a = _path(team, name="Тип А")
    path_b = _path(team, name="Тип Б")
    only_in_a = _zone(team, name="Одинокий в А", intake_path=path_a, sort_order=0)
    _zone(team, name="Домен в Б", intake_path=path_b, sort_order=0)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_move_zone", args=[only_in_a.pk, "down"]), follow=True
    )
    only_in_a.refresh_from_db()
    assert only_in_a.sort_order == 0  # It is the only item in its group.
    messages_text = [str(m) for m in resp.context["messages"]]
    assert any("edge" in m.lower() or "кра" in m.lower() for m in messages_text)


def test_intake_tree_move_zone_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_path = _path(other_team)
    other_zone = _zone(other_team, intake_path=other_path, sort_order=0)
    _zone(other_team, name="Сосед", intake_path=other_path, sort_order=1)

    c = Client()
    c.force_login(lead)
    resp = c.post(reverse("admin:intake_tree_move_zone", args=[other_zone.pk, "down"]))
    assert resp.status_code == 404
    other_zone.refresh_from_db()
    assert other_zone.sort_order == 0


def test_intake_tree_rename_path_updates_name_and_description():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Старое имя", description="Старое описание")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_rename_path", args=[path.pk]),
        {"name": "Новое имя", "description": "Новое описание"},
    )
    assert resp.status_code == 302
    path.refresh_from_db()
    assert path.name == "Новое имя"
    assert path.description == "Новое описание"


def test_intake_tree_rename_path_rejects_duplicate_name():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    _path(team, name="Занято")
    path = _path(team, name="Свободно")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_rename_path", args=[path.pk]),
        {"name": "Занято", "description": ""},
        follow=True,
    )
    path.refresh_from_db()
    assert path.name == "Свободно"
    messages_text = [str(m) for m in resp.context["messages"]]
    assert any("Занято" in m or "already exists" in m.lower() for m in messages_text)


def test_intake_tree_rename_path_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_path = _path(other_team, name="Чужой")

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_rename_path", args=[other_path.pk]),
        {"name": "Переименовано", "description": ""},
    )
    assert resp.status_code == 404
    other_path.refresh_from_db()
    assert other_path.name == "Чужой"


def test_intake_tree_rename_zone_updates_name_and_description():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    zone = _zone(team, name="Старое имя", description="Старое описание", intake_path=path)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_rename_zone", args=[zone.pk]),
        {"name": "Новое имя", "description": "Новое описание"},
    )
    assert resp.status_code == 302
    zone.refresh_from_db()
    assert zone.name == "Новое имя"
    assert zone.description == "Новое описание"


def test_intake_tree_rename_zone_rejects_duplicate_name_within_same_path():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    existing = _zone(team, name="Уже занято", intake_path=path)
    zone = _zone(team, name="Можно переименовать", intake_path=path)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_rename_zone", args=[zone.pk]),
        {"name": existing.name, "description": zone.description},
        follow=True,
    )

    zone.refresh_from_db()
    assert zone.name == "Можно переименовать"
    messages = [str(m) for m in resp.context["messages"]]
    assert any("already exists" in m.lower() or "уже" in m.lower() for m in messages)


def test_intake_tree_rename_zone_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_zone = _zone(other_team, name="Чужой домен")

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_rename_zone", args=[other_zone.pk]),
        {"name": "Переименовано"},
    )
    assert resp.status_code == 404
    other_zone.refresh_from_db()
    assert other_zone.name == "Чужой домен"


def test_intake_tree_edit_template_updates_text():
    """Edit existing template text directly from the intake-tree page."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    template = _template(team, key="tmpl", text="old text {channel_link}")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_edit_template", args=[template.pk]),
        {"text": "new text {channel_link}"},
    )
    assert resp.status_code == 302
    template.refresh_from_db()
    assert template.text == "new text {channel_link}"
    assert template.key == "tmpl"  # Editing text does not change the key.


def test_intake_tree_edit_template_rejects_unknown_placeholder():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    template = _template(team, key="tmpl", text="old text")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_edit_template", args=[template.pk]),
        {"text": "{unknown_placeholder}"},
        follow=True,
    )
    template.refresh_from_db()
    assert template.text == "old text"
    messages = [str(m) for m in resp.context["messages"]]
    assert any(messages)


def test_intake_tree_edit_template_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_template = _template(other_team, key="tmpl", text="unchanged")

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_edit_template", args=[other_template.pk]),
        {"text": "hacked"},
    )
    assert resp.status_code == 404
    other_template.refresh_from_db()
    assert other_template.text == "unchanged"


def test_intake_tree_shows_team_templates_block_with_edit_form():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team)
    template = _template(team, key="metrics-stub", text="see {channel_link}")
    _zone(team, name="С шаблоном", intake_path=path, outcome_type=ZoneOutcomeType.SUGGEST, template=template)
    # Include templates that are not referenced by any zone.
    orphan_template = _template(team, key="unused", text="orphan text")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    # Template keys provide a language-independent marker for the localized
    # section heading.
    assert "metrics-stub" in body
    assert "unused" in body
    assert reverse("admin:intake_tree_edit_template", args=[template.pk]) in body
    assert reverse("admin:intake_tree_edit_template", args=[orphan_template.pk]) in body


def test_intake_tree_attach_zone_to_existing_path():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Готовый тип")
    orphan = _zone(team, name="Сирота")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_attach_zone", args=[orphan.pk]),
        {"intake_path": path.pk},
    )
    assert resp.status_code == 302
    orphan.refresh_from_db()
    assert orphan.intake_path_id == path.pk


def test_intake_tree_attach_zone_requires_a_path_from_the_same_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    own_orphan = _zone(own_team, name="Сирота")
    other_path = _path(other_team, name="Чужой тип")

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_attach_zone", args=[own_orphan.pk]),
        {"intake_path": other_path.pk},
        follow=True,
    )
    own_orphan.refresh_from_db()
    assert own_orphan.intake_path_id is None
    messages_text = [str(m) for m in resp.context["messages"]]
    assert any("Could not attach" in m or "не удалось" in m.lower() for m in messages_text)


def test_intake_tree_attach_zone_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_path = _path(other_team)
    other_orphan = _zone(other_team, name="Чужая сирота")

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_attach_zone", args=[other_orphan.pk]),
        {"intake_path": other_path.pk},
    )
    assert resp.status_code == 404
    other_orphan.refresh_from_db()
    assert other_orphan.intake_path_id is None


def test_intake_tree_attach_zone_new_path_creates_path_and_attaches():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    orphan = _zone(team, name="Сирота")

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_attach_zone_new_path", args=[orphan.pk]),
        {"name": "Новый тип"},
    )
    assert resp.status_code == 302
    new_path = IntakePath.objects.get(team=team, name="Новый тип")
    orphan.refresh_from_db()
    assert orphan.intake_path_id == new_path.pk


def test_intake_tree_attach_zone_new_path_scoped_to_own_team():
    lead = _staff_with_all_perms("lead")
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_orphan = _zone(other_team, name="Чужая сирота")

    c = Client()
    c.force_login(lead)
    resp = c.post(
        reverse("admin:intake_tree_attach_zone_new_path", args=[other_orphan.pk]),
        {"name": "Новый тип"},
    )
    assert resp.status_code == 404
    assert not IntakePath.objects.filter(team=other_team, name="Новый тип").exists()
    other_orphan.refresh_from_db()
    assert other_orphan.intake_path_id is None


def test_intake_tree_orphan_zones_are_not_shamed_and_attach_forms_render():
    """Present legacy orphan domains neutrally with both attachment options."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Есть тип")
    orphan = _zone(team, name="Легаси-домен")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "Если типов обращений нет, эти направления доступны сразу в форме обращения." in body
    assert reverse("admin:intake_tree_attach_zone", args=[orphan.pk]) in body
    assert reverse("admin:intake_tree_attach_zone_new_path", args=[orphan.pk]) in body
    assert path.name in body  # Offer an accessible path as an attachment target.


def test_intake_tree_toggle_path_deactivate_without_active_zones_needs_no_confirmation():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, is_active=True)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:intake_tree_toggle_path", args=[path.pk]))
    assert resp.status_code == 302
    assert "confirm-deactivate" not in resp["Location"]
    path.refresh_from_db()
    assert path.is_active is False


def test_intake_tree_toggle_path_deactivate_with_active_zones_redirects_to_confirm():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, is_active=True)
    _zone(team, name="Активный домен", intake_path=path, is_active=True)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:intake_tree_toggle_path", args=[path.pk]))
    assert resp.status_code == 302
    assert resp["Location"] == reverse(
        "admin:intake_tree_confirm_deactivate_path", args=[path.pk]
    )
    path.refresh_from_db()
    assert path.is_active is True  # No deactivation without confirmation.


def test_intake_tree_confirm_deactivate_page_shows_active_zone_count():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="С активными доменами", is_active=True)
    _zone(team, name="Домен 1", intake_path=path, is_active=True)
    _zone(team, name="Домен 2", intake_path=path, is_active=True)
    _zone(team, name="Неактивный", intake_path=path, is_active=False)

    c = Client()
    c.force_login(su)
    resp = c.get(
        reverse("admin:intake_tree_confirm_deactivate_path", args=[path.pk])
    )
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "С активными доменами" in body
    assert "2" in body  # Count active domains only.


def test_intake_tree_toggle_path_deactivates_when_confirmed():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, is_active=True)
    _zone(team, name="Активный домен", intake_path=path, is_active=True)

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:intake_tree_toggle_path", args=[path.pk]), {"confirm": "1"}
    )
    assert resp.status_code == 302
    assert "confirm-deactivate" not in resp["Location"]
    path.refresh_from_db()
    assert path.is_active is False


def test_intake_tree_toggle_path_reactivating_needs_no_confirmation():
    """Require confirmation only when deactivation would hide active domains."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, is_active=False)
    _zone(team, name="Активный домен", intake_path=path, is_active=True)

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:intake_tree_toggle_path", args=[path.pk]))
    assert resp.status_code == 302
    assert "confirm-deactivate" not in resp["Location"]
    path.refresh_from_db()
    assert path.is_active is True


def test_intake_tree_confirm_deactivate_page_scoped_to_own_team():
    lead = User.objects.create_user("lead", password="x", is_staff=True)
    own_team, other_team = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    other_path = _path(other_team, is_active=True)

    c = Client()
    c.force_login(lead)
    resp = c.get(
        reverse("admin:intake_tree_confirm_deactivate_path", args=[other_path.pk])
    )
    assert resp.status_code == 404


def test_intake_tree_renders_move_and_rename_forms():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Путь с M2-формами")
    zone = _zone(team, name="Домен с M2-формами", intake_path=path, sort_order=0)
    # Add a second domain so both move directions are meaningful in the group.
    _zone(team, name="Сосед по типу", intake_path=path, sort_order=1)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert reverse("admin:intake_tree_move_zone", args=[zone.pk, "down"]) in body
    assert reverse("admin:intake_tree_rename_path", args=[path.pk]) in body
    assert reverse("admin:intake_tree_rename_zone", args=[zone.pk]) in body


def test_intake_tree_move_buttons_hidden_at_edges():
    """Hide move controls at group edges instead of rendering silent no-ops."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Единственный", sort_order=0)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert reverse("admin:intake_tree_move_path", args=[path.pk, "up"]) not in body
    assert reverse("admin:intake_tree_move_path", args=[path.pk, "down"]) not in body


def test_intake_tree_has_no_leaked_template_comment_text():
    """A single-line `{# ... #}` comment tag written across two lines isn't
    recognized by Django as one tag, and used to get printed literally on the
    page. The tag was replaced with a block `comment`/`endcomment` — no
    leftover dev-comment markers should leak onto the page."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    _path(team, name="Путь")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    # Generic tokens may legitimately appear in CSS comments. Assert only that
    # template-comment and internal-spec text never reaches user-visible output.
    for leaked in ("спека §", "{#"):
        assert leaked not in body, leaked


def test_intake_tree_mini_actions_grouped_in_one_row():
    """Group related path and domain actions into one compact action row."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Путь с рядом кнопок")
    _zone(team, name="Домен с рядом кнопок", intake_path=path)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    # Render action rows for both a path header and a domain row.
    assert body.count('class="it-mini-row"') >= 2


def test_intake_tree_outcome_visibility_script_present_and_scoped_per_form():
    """Use form-local selectors for outcome-field visibility.

    Multiple mini forms share field IDs, so each script must query within its
    own form.
    """
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    path = _path(team, name="Путь")
    _zone(team, name="Домен", intake_path=path)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    body = resp.content.decode("utf-8")
    assert "FIELDS_BY_OUTCOME" in body
    assert "form.querySelector" in body
    assert "getElementById(\"id_outcome_type\")" not in body
    assert "getElementById('id_outcome_type')" not in body


def test_team_change_form_zone_inline_title_is_not_doubled():
    """Render the localized Zone inline heading exactly once.

    The obsolete duplicate translation suffix must not appear on the Team form.
    """
    su = User.objects.create_superuser("intake-uat", "intake-uat@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.get(
        reverse("admin:core_team_change", args=[team.pk]),
        HTTP_HOST="127.0.0.1",
    )
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")

    assert "«3." not in body
    assert "отдельно, в разделе" not in body
    # Render one inline heading without a duplicated suffix.
    assert body.count("Направления (действия бота настраиваются в разделе «Схема обращений»)") == 1


def test_zone_add_form_shows_slack_option_limit_help_text():
    su = User.objects.create_superuser("su", "su@example.org", "x")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_add"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Макс 75 символов (лимит Slack)." in body


def test_zone_add_form_embeds_char_counter_script_for_name_and_description():
    su = User.objects.create_superuser("su", "su@example.org", "x")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_add"))
    body = resp.content.decode("utf-8")
    assert "scb-char-counter" in body
    assert '{"name": 75, "description": 75}' in body


def test_intake_path_add_form_shows_option_and_title_limits_for_name():
    su = User.objects.create_superuser("su", "su@example.org", "x")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_intakepath_add"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    # Document both the option-text limit and the shorter step-title limit.
    assert "75" in body
    assert "24" in body


def test_intake_path_add_form_embeds_char_counter_script_for_name_and_description():
    su = User.objects.create_superuser("su", "su@example.org", "x")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_intakepath_add"))
    body = resp.content.decode("utf-8")
    assert "scb-char-counter" in body
    assert '{"name": 75, "description": 75}' in body


def test_intake_path_admin_get_fieldsets_survives_missing_description(monkeypatch):
    from core.admin import IntakePathModelAdmin

    no_description_fieldsets = (
        (None, {"fields": ("team", "name", "description")}),
    ) + tuple(IntakePathModelAdmin.fieldsets[1:])
    monkeypatch.setattr(IntakePathModelAdmin, "fieldsets", no_description_fieldsets)

    su = User.objects.create_superuser("su_n4", "su_n4@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_intakepath_add"))
    assert resp.status_code == 200


def test_intake_template_add_form_shows_text_limit_help_text():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_intaketemplate_add"), {"team": team.id})
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Макс 3000 символов (лимит Slack)." in body


def test_intake_template_add_form_embeds_char_counter_script_for_text():
    su = User.objects.create_superuser("su", "su@example.org", "x")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_intaketemplate_add"))
    body = resp.content.decode("utf-8")
    assert "scb-char-counter" in body
    assert '{"text": 3000}' in body


def test_zone_add_form_rejects_name_over_slack_option_limit_with_russian_error():
    """Reject names above the Slack option limit with a localized field error."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:core_zone_add"),
        {
            "team": team.id,
            "name": "Д" * 76,
            "description": "",
            "sort_order": 0,
            "is_active": "on",
            "duty_role": "",
            "duty_calendar": "",
            "outcome_type": ZoneOutcomeType.MIRROR,
            "target_channel_id": "",
            "template": "",
        },
    )
    assert resp.status_code == 200
    assert not Zone.objects.filter(team=team, name="Д" * 76).exists()
    body = resp.content.decode("utf-8")
    assert "Длиннее лимита Slack для этого варианта" in body


def test_intake_path_add_form_rejects_name_over_title_limit_with_russian_error():
    """Truncate a step-two modal title even when the path fits option text."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:core_intakepath_add"),
        {
            "team": team.id,
            "name": "Д" * 25,
            "description": "",
            "sort_order": 0,
            "is_active": "on",
        },
    )
    assert resp.status_code == 200
    assert not IntakePath.objects.filter(team=team, name="Д" * 25).exists()
    body = resp.content.decode("utf-8")
    assert "заголовке окна выбора направления" in body


def test_intake_template_add_form_rejects_text_over_slack_text_limit_with_russian_error():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()

    c = Client()
    c.force_login(su)
    resp = c.post(
        reverse("admin:core_intaketemplate_add"),
        {"team": team.id, "key": "too-long", "text": "A" * 3001},
    )
    assert resp.status_code == 200
    assert not IntakeTemplate.objects.filter(team=team, key="too-long").exists()
    body = resp.content.decode("utf-8")
    assert "Длиннее лимита Slack для текста" in body


def test_new_type_redisplays_invalid_input_for_the_correct_team(client):
    user = User.objects.create_superuser("owner")
    client.force_login(user)
    other = _team("aaa")
    _path(other, name="Other team's draft")
    team = _team("zzz")
    _path(team, name="Existing")
    url = reverse("admin:intake_tree_add_path")
    payload = {"team": team.pk, "name": "Existing", "description": "Our draft",
               "routing_mode": "direct", "outcome_type": "suggest", "new_template_text": "Original text",
               "show_errors": "inline"}
    page = client.post(url, payload)
    assert page.status_code == 200
    assert page.context["preview_team"] == team
    assert page.context["add_path_form"].is_bound
    assert "name" in page.context["add_path_form"].errors
    html = page.content.decode()
    assert "Our draft" in html and "Original text" in html
    assert "Other team&#x27;s draft" not in html
    assert not team.intake_templates.exists()
    client.post(url, {**payload, "name": "Corrected"})
    assert team.intake_paths.get(name="Corrected").template.text == "Original text"
    assert not other.intake_templates.exists()


def test_builder_identifies_conflicts_and_the_exact_choice_hidden_by_slack(client, monkeypatch):
    from core import dashboards

    monkeypatch.setattr(dashboards, "MAX_STATIC_SELECT_OPTIONS", 1)
    team = _team()
    conflict = _path(team, "Первый", outcome_type="mirror", sort_order=0)
    _zone(team, "Двойная настройка", intake_path=conflict)
    _path(team, "Выключен", outcome_type="mirror", sort_order=1, is_active=False)
    path = _path(team, "Второй", sort_order=2)
    topic = _zone(team, "Видно", intake_path=path, outcome_type="mirror", sort_order=0)
    _zone(team, "Скрыто", intake_path=path, outcome_type="mirror", sort_order=1)
    for i in range(2):
        _zone(team, f"Отдел {i}", intake_path=path, parent=topic, duty_role="docs", outcome_type="", sort_order=i)
    client.force_login(User.objects.create_superuser("editor"))
    rows = client.get(reverse("admin:intake_tree"), {"team": team.pk}).context["paths"]
    assert rows[0]["problems"]
    assert not rows[1]["problems"]
    assert rows[2]["problems"]
    first, second = rows[2]["rows"]
    assert not first["problems"] and second["problems"]
    assert not first["departments"][0]["problems"] and first["departments"][1]["problems"]
