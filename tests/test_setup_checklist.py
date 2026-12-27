"""The home-page onboarding checklist follows the request lifecycle.
Each step is detected from real application state rather than merely finding
some database row. This replaces the old checklist that covered only team
creation, the first request, and a flat list of follow-up configuration.
The tests below exercise the resulting ordered-step model.

The legacy form subsystem was removed, along with its optional-form step and
the corresponding test.
"""

from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import (
    DutyCalendar,
    DutyMember,
    DutyRosterEntry,
    IntakePath,
    IntakeOutcomeLog,
    Request,
    RequestStatus,
    Team,
    Zone,
    ZoneOutcomeType,
)

pytestmark = pytest.mark.django_db


def _team(trigger="it"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_{trigger}", created_by="t"
    )


def _fill_duty_roster_today(team):
    """Create today's duty entry in the team timezone.
    The checklist uses the same timezone-aware resolution as
    `core.services.duty.roster.get_roster_duty`, not settings.TIME_ZONE."""
    member = DutyMember.objects.create(team=team, slack_user_id="U1", is_active=True)
    today = timezone.now().astimezone(ZoneInfo(team.duty_tz)).date()
    return DutyRosterEntry.objects.create(team=team, date=today, member=member)


def _request(team, ts="1.1"):
    return Request.objects.create(
        team=team,
        source_channel_id="C1",
        source_root_ts=ts,
        source_invocation_ts=ts,
        author_user_id="U_AUTHOR",
        question_text="вопрос",
        status=RequestStatus.OPEN,
    )


def _working_schema(team):
    """Create an active path with a valid active stub-link outcome.
    A target channel is required because outcome validation treats a missing
    channel or channel-link placeholder as a configuration problem."""
    path = IntakePath.objects.create(team=team, name="Вопрос", is_active=True)
    Zone.objects.create(
        team=team,
        intake_path=path,
        name="HR",
        is_active=True,
        outcome_type=ZoneOutcomeType.STUB_LINK,
        target_channel_id="C123TARGET",
    )
    return path


def test_empty_base_shows_not_done_checklist():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)

    resp = c.get(reverse("admin:index"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Настройка команды" in body
    assert "Команда создана" not in body
    assert "Схема обращений настроена" not in body
    assert "Дежурства заполнены" not in body
    assert "Активность в Slack" in body
    # With no teams, the hero points to step 1 and later steps are unreachable.
    assert "Создать команду" in body
    assert reverse("admin:core_team_add") not in body
    assert reverse("admin:teams") + "?new=1" in body
    assert c.get(reverse("admin:teams"), {"new": "1"}).status_code == 200
    assert "Проверьте бота в Slack" not in body


def test_team_created_flips_step_one_next_becomes_schema():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    _team("it")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    body = resp.content.decode("utf-8")

    assert "Настройка команды" in body
    # Once step 1 is complete, the hero no longer offers team creation.
    assert "Создать команду" not in body
    # The schema step and its call to action are now the next incomplete item.
    assert "Настроить схему обращений" in body


def test_schema_and_duty_required_before_bot_tested_instructions_shown():
    """Show the Slack bot-test instruction only when step 4 is next.
    Team creation, schema setup, and duty configuration must all be complete
    before the ordered checklist exposes that call to action."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team("it")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    body = resp.content.decode("utf-8")
    assert "Проверьте бота в Slack" not in body

    _working_schema(team)
    _fill_duty_roster_today(team)

    resp = c.get(reverse("admin:index"))
    body = resp.content.decode("utf-8")
    assert "Проверьте бота в Slack" in body
    assert f"!{team.trigger}</code>" in body


def test_all_required_done_flips_header_and_hides_instructions():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team("it")
    _working_schema(team)
    _fill_duty_roster_today(team)
    _request(team)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    body = resp.content.decode("utf-8")

    assert "Все включённые типы обращений настроены. Раньше бот уже обрабатывал обращения в Slack." in body
    assert "Проверьте бота в Slack" not in body


def test_schema_step_requires_domain_without_outcome_problems():
    """The schema step requires an active domain without outcome problems.
    A path without domains does not count. Nor does a domain whose outcome
    lacks required configuration, such as a duty ping without a duty role.
    Merely having database rows must never complete the step."""
    from core.dashboards import setup_checklist

    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team("it")

    # A path without domains does not count.
    IntakePath.objects.create(team=team, name="Пустой путь", is_active=True)
    checklist = setup_checklist(su)
    schema_step = next(s for s in checklist["steps"] if s["key"] == "schema")
    assert schema_step["done"] is False

    # A DUTY_PING domain without duty_role also does not count.
    path2 = IntakePath.objects.create(team=team, name="Путь с проблемой", is_active=True)
    Zone.objects.create(
        team=team,
        intake_path=path2,
        name="Broken",
        is_active=True,
        outcome_type=ZoneOutcomeType.DUTY_PING,
    )
    checklist = setup_checklist(su)
    schema_step = next(s for s in checklist["steps"] if s["key"] == "schema")
    assert schema_step["done"] is False

    # One working branch must not mask the other two active branches.
    valid = _working_schema(team)
    checklist = setup_checklist(su)
    assert not checklist["steps"][1]["done"]
    assert {p.name for p in checklist["incomplete_paths"]} == {"Пустой путь", "Путь с проблемой"}
    IntakePath.objects.filter(team=team).exclude(pk=valid.pk).update(is_active=False)
    checklist = setup_checklist(su)
    schema_step = next(s for s in checklist["steps"] if s["key"] == "schema")
    assert schema_step["done"] is True


def test_duty_step_accepts_calendar_fallback_without_roster():
    from core.dashboards import setup_checklist

    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team("it")

    checklist = setup_checklist(su)
    duty_step = next(s for s in checklist["steps"] if s["key"] == "duty")
    assert duty_step["done"] is False

    calendar = DutyCalendar.objects.create(team=team, name="Осн.", calendar_id="c@x", is_active=True)
    checklist = setup_checklist(su)
    assert next(s for s in checklist["steps"] if s["key"] == "duty")["done"] is False
    calendar.is_default = True
    calendar.save(update_fields=["is_default"])
    checklist = setup_checklist(su)
    duty_step = next(s for s in checklist["steps"] if s["key"] == "duty")
    assert duty_step["done"] is True


def test_bot_tested_step_accepts_intake_outcome_log_without_request():
    """Step 4 accepts an immediate response recorded by IntakeOutcomeLog.
    Both that outcome and a full Request prove that the Slack intake flow ran
    successfully."""
    from core.dashboards import setup_checklist

    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team("it")

    checklist = setup_checklist(su)
    bot_step = next(s for s in checklist["steps"] if s["key"] == "bot_tested")
    assert bot_step["done"] is False

    IntakeOutcomeLog.objects.create(
        team=team,
        outcome_type=ZoneOutcomeType.STUB_LINK,
        slack_user_id="U1",
        source_channel_id="C1",
        message_ts="1.1",
    )
    checklist = setup_checklist(su)
    bot_step = next(s for s in checklist["steps"] if s["key"] == "bot_tested")
    assert bot_step["done"] is True


def test_no_optional_steps_after_form_subsystem_removal():
    """Do not render optional form steps after removing the legacy subsystem.
    The optional-form item and its expandable follow-up section no longer
    exist."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team("it")
    _working_schema(team)
    _fill_duty_roster_today(team)
    _request(team)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    body = resp.content.decode("utf-8")
    assert "Все включённые типы обращений настроены. Раньше бот уже обрабатывал обращения в Slack." in body
    assert "Донастройка" not in body
    assert "— необязательно" not in body


def test_lead_sees_only_own_team_checklist_state():
    from core.models import TeamMembership

    lead = User.objects.create_user("lead", password="x", is_staff=True)
    own_team = _team("aa")
    other_team = _team("bb")
    TeamMembership.objects.create(user=lead, team=own_team)
    _working_schema(other_team)  # Another team's schema must not complete the step.
    _request(other_team, ts="9.1")  # Another team's request must not complete it.

    c = Client()
    c.force_login(lead)
    resp = c.get(reverse("admin:index"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    # The lead owns a team but no schema or request: step 1 is done, schema is
    # next, and the Slack test instruction is still hidden.
    assert "Создать команду" not in body
    assert "Схема обращений настроена" not in body
    assert "Проверьте бота в Slack" not in body


def test_unassigned_staff_gets_access_help_not_a_create_link(client):
    user = User.objects.create_user("newlead", is_staff=True)
    client.force_login(user)
    _team("secret")
    response = client.get(reverse("admin:index"))
    assert response.status_code == 200
    body = response.content.decode().split('id="hero-module"', 1)[1]
    assert "скажите администратору" in body.lower()
    assert "Доступ к командам" in body
    assert "У вас нет прав на просмотр" not in response.content.decode()
    assert "secret" not in body and "Создать команду" not in body
    assert "Настроить схему" not in body
    assert reverse("admin:core_team_add") not in body
    assert client.get(reverse("admin:core_team_add")).status_code == 403


@pytest.mark.parametrize("history", [True, False])
def test_disabled_team_cannot_be_ready_or_asked_to_test(client, history):
    user = User.objects.create_superuser("su")
    client.force_login(user)
    team = _team()
    _working_schema(team)
    if history:
        _request(team)
    Team.objects.filter(pk=team.pk).update(is_active=False)
    response = client.get(reverse("admin:index"), {"team": team.pk})
    checklist = response.context["setup_checklist"]
    assert not checklist["all_required_done"]
    body = response.content.decode()
    assert "Приём обращений отключён" in body
    assert reverse("admin:teams") + f"?team={team.pk}" in body
    assert "Проверьте бота в Slack" not in body
    assert "Все включённые типы обращений настроены" not in body


def test_mixed_setup_points_only_to_unfinished_paths_and_recovers(client):
    user = User.objects.create_superuser("su")
    client.force_login(user)
    team = _team()
    _working_schema(team)
    _request(team)
    broken = [IntakePath.objects.create(team=team, name=f"Тип {i}") for i in range(10)]
    IntakePath.objects.create(team=team, name="Скрытый", is_active=False)
    response = client.get(reverse("admin:index"))
    body = response.content.decode()
    assert "Все включённые типы обращений настроены" not in body
    assert "Осталось настроить типы обращений" in body
    assert "Скрытый" not in body
    assert "Схема обращений настроена" not in body
    assert len(response.context["setup_checklist"]["incomplete_paths"]) == 10
    assert response.context["setup_checklist"]["path_count"] == 11
    assert response.context["setup_checklist"]["ready_count"] == 1
    for path in broken:
        assert reverse("admin:intake_tree") + f"?team={team.pk}#path-{path.pk}" in body
    IntakePath.objects.filter(pk__in=[p.pk for p in broken]).update(
        outcome_type=ZoneOutcomeType.STUB_LINK, target_channel_id="C123TARGET",
    )
    assert client.get(reverse("admin:index")).context["setup_checklist"]["all_required_done"]


def test_disabled_parent_cannot_contribute_a_working_or_broken_route():
    from core.dashboards import setup_checklist

    user = User.objects.create_superuser("su")
    team = _team()
    path = _working_schema(team)
    parent = Zone.objects.get(intake_path=path)
    parent.outcome_type = ZoneOutcomeType.MIRROR
    parent.is_active = False
    parent.save()
    child = Zone.objects.create(team=team, intake_path=path, parent=parent, name="Отдел", duty_role="qa")
    assert not setup_checklist(user)["steps"][1]["done"]
    Zone.objects.filter(pk=child.pk).update(duty_role="")
    Zone.objects.create(team=team, intake_path=path, name="Другой", outcome_type=ZoneOutcomeType.STUB_LINK,
                        target_channel_id="C123TARGET")
    assert setup_checklist(user)["steps"][1]["done"]
    Zone.objects.filter(pk=parent.pk).update(is_active=True)
    assert not setup_checklist(user)["steps"][1]["done"]


def test_integrity_and_home_agree_after_disabling_unfinished_path():
    from core.dashboards import setup_checklist
    from core.services.team_integrity import check_team

    team = _team()
    _working_schema(team)
    user = User.objects.create_superuser("su")
    path = IntakePath.objects.create(team=team, name="Пустой")
    assert check_team(team)
    assert not setup_checklist(user)["steps"][1]["done"]
    path.is_active = False
    path.save()
    assert not check_team(team)
    assert setup_checklist(user)["steps"][1]["done"]


def test_home_route_queries_bounded_for_repeated_duty_roles(django_assert_max_num_queries):
    from core.services.team_integrity import active_routing, duty_configuration

    team = _team()
    _fill_duty_roster_today(team)
    for i in range(12):
        path = IntakePath.objects.create(team=team, name=f"Track {i}")
        Zone.objects.create(team=team, intake_path=path, name=f"Topic {i}", outcome_type=ZoneOutcomeType.MIRROR)
    with django_assert_max_num_queries(5):
        routes, incomplete = active_routing(team)
        assert len(routes) == 12 and not incomplete
        assert duty_configuration(team, routes)["roster_today"]


def test_home_work_queue_and_today_follow_the_selected_team(client):
    from datetime import timedelta

    client.force_login(User.objects.create_superuser("superuser"))
    a, b = _team("aaa"), _team("zzz")
    _working_schema(b)
    _request(a, "1.1")
    item = _request(b, "1.2")
    deadline = timezone.now() + timedelta(days=2)
    Request.objects.filter(pk=item.pk).update(sla_deadline=deadline)
    Request.objects.filter(pk=_request(b, "1.3").pk).update(status=RequestStatus.CLOSED)
    for team, name in ((a, "Another person"), (b, "Our duty officer")):
        entry = _fill_duty_roster_today(team)
        DutyMember.objects.filter(pk=entry.member_id).update(display_name=name)
    response = client.get(reverse("admin:index"), {"team": b.pk})
    page = response.content.decode()
    checklist = response.context["setup_checklist"]
    assert checklist["queue"] == {"open": 1, "deadline": deadline}
    assert "Our duty officer" in page and "Another person" not in page
    assert page.index('id="hero-module"') < page.index('id="tools-module"')
    assert f'team__id__exact={b.pk}&amp;status__exact=open' in page
    assert 'id="setup-team"' in page
    assert 'id="open-requests"' in page


def test_home_observer_can_open_setup_without_edit_prompts(client):
    from django.contrib.auth.models import Permission
    from core.models import TeamMembership

    observer = User.objects.create_user("reader", is_staff=True)
    observer.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="view_team"))
    team = _team()
    TeamMembership.objects.create(user=observer, team=team)
    client.force_login(observer)
    client.cookies["django_language"] = "en"
    url = reverse("admin:index")
    page = client.get(url, {"team": team.pk}).content.decode()
    assert "View only" in page and "Configure request routing" not in page
    assert f'{reverse("admin:intake_tree")}?team={team.pk}' in page
    _working_schema(team)
    _request(team)
    page = client.get(url, {"team": team.pk}).content.decode()
    assert reverse("admin:core_request_changelist") not in page
    assert 'id="open-requests"' not in page
    Team.objects.filter(pk=team.pk).update(is_active=False)
    page = client.get(url, {"team": team.pk}).content.decode()
    assert "Enable requests" not in page
    assert "Test the bot in Slack" not in page


def test_ready_draft_points_to_enablement_before_live_test(client):
    client.force_login(User.objects.create_superuser("owner"))
    client.cookies["django_language"] = "en"
    team = _team()
    _working_schema(team)
    Team.objects.filter(pk=team.pk).update(is_active=False)
    page = client.get(reverse("admin:index"), {"team": team.pk}).content.decode()
    assert "Enable requests" in page
    assert f'{reverse("admin:teams")}?team={team.pk}#settings-accepting' in page
    assert "Test the bot in Slack" not in page
    assert f'{reverse("admin:connectivity_check", args=[team.pk])}' in page
    assert f'{reverse("admin:intake_tree")}?team={team.pk}&amp;tab=preview' in page


def test_first_login_shows_copyable_access_request_without_foreign_data(client):
    user = User.objects.create_user("new-admin", email="new@example.org", is_staff=True)
    _team("foreign")
    client.force_login(user)
    page = client.get(reverse("admin:index")).content.decode()
    assert 'id="access-request"' in page
    assert "new@example.org" in page
    assert "foreign" not in page
    assert "id=\"tools-module\"" not in page


def test_home_identifies_the_unstaffed_role_on_active_routes_only(client):
    client.force_login(User.objects.create_superuser("owner"))
    team = _team()
    _fill_duty_roster_today(team)
    IntakePath.objects.create(team=team, name="Inbox", outcome_type="mirror")
    IntakePath.objects.create(team=team, name="Reviews", outcome_type="mirror", duty_role="editor")
    IntakePath.objects.create(team=team, name="Former", outcome_type="mirror", duty_role="hidden", is_active=False)
    response = client.get(reverse("admin:index"), {"team": team.pk})
    html = response.content.decode()
    assert 'data-open-duty="editor"' in html
    assert 'data-open-duty="hidden"' not in html and 'data-open-duty="default"' not in html
    assert "None" not in html


def test_conflicting_type_cannot_be_ready_or_request_duty():
    from core.services.team_integrity import active_routing

    team = _team()
    path = _working_schema(team)
    IntakePath.objects.filter(pk=path.pk).update(outcome_type=ZoneOutcomeType.MIRROR, duty_role="hidden")
    assert active_routing(team) == ([], [path])
    Zone.objects.filter(intake_path=path).update(is_active=False)
    assert active_routing(team) == ([path], [])


@pytest.mark.parametrize("level", ["path", "topic", "department"])
def test_hidden_slack_option_is_not_ready_and_does_not_add_a_duty_requirement(level):
    from core.services.intake import MAX_STATIC_SELECT_OPTIONS
    from core.services.team_integrity import active_routing

    team = _team()
    path = None
    parent = None
    if level != "path":
        path = IntakePath.objects.create(team=team, name="Вопрос")
    if level == "department":
        parent = Zone.objects.create(team=team, intake_path=path, name="Отделы",
                                     outcome_type=ZoneOutcomeType.MIRROR, duty_role="base")
    model = IntakePath if level == "path" else Zone
    extra = {} if level == "path" else {"intake_path": path, "parent": parent}
    options = model.objects.bulk_create([
        model(team=team, name=f"Вариант {i}", sort_order=i,
              outcome_type="" if parent else ZoneOutcomeType.MIRROR,
              duty_role="hidden" if i == MAX_STATIC_SELECT_OPTIONS else "base", **extra)
        for i in range(MAX_STATIC_SELECT_OPTIONS + 1)
    ])
    routes, incomplete = active_routing(team)
    assert incomplete == [path or options[-1]]
    assert len(routes) == MAX_STATIC_SELECT_OPTIONS + int(parent is not None)
    assert all(route.duty_role != "hidden" for route in routes)
    model.objects.filter(pk=options[0].pk).update(is_active=False)
    routes, incomplete = active_routing(team)
    assert not incomplete and any(route.duty_role == "hidden" for route in routes)
