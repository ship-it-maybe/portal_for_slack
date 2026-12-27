import re

import pytest
from django.contrib import admin as dj_admin
from django.contrib.auth.models import Permission, User
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.db import connection

from core.admin_order import MENU_CHAPTERS
from core.models import (
    BotSettings,
    IntakeOutcomeLog,
    IntakePath,
    MirrorDirection,
    MirrorEvent,
    Request,
    RequestStatus,
    Team,
    TeamMembership,
    Zone,
    ZoneOutcomeType,
)

pytestmark = pytest.mark.django_db


def _req(user):
    r = RequestFactory().get("/admin/")
    r.user = user
    return r


def _staff_with_all_perms(username):
    u = User.objects.create_user(username, password="x", is_staff=True)
    u.user_permissions.set(Permission.objects.all())
    return u


def _teams():
    t1 = Team.objects.create(trigger="aa", internal_channel_id="C1", created_by="x")
    t2 = Team.objects.create(trigger="bb", internal_channel_id="C2", created_by="x")
    return t1, t2


def test_team_queryset_row_level_scoped():
    u1 = _staff_with_all_perms("u1")
    t1, t2 = _teams()
    TeamMembership.objects.create(user=u1, team=t1)

    ma = dj_admin.site._registry[Team]
    assert list(ma.get_queryset(_req(u1))) == [t1]


def test_team_object_permission_blocks_foreign():
    u1 = _staff_with_all_perms("u1")
    t1, t2 = _teams()
    TeamMembership.objects.create(user=u1, team=t1)

    ma = dj_admin.site._registry[Team]
    assert ma.has_change_permission(_req(u1), t1) is True
    assert ma.has_change_permission(_req(u1), t2) is False
    assert ma.has_view_permission(_req(u1), t2) is False
    assert ma.has_delete_permission(_req(u1), t2) is False


def test_only_superuser_creates_teams():
    u1 = _staff_with_all_perms("u1")
    su = User.objects.create_superuser("su", "su@example.org", "x")
    ma = dj_admin.site._registry[Team]
    assert ma.has_add_permission(_req(u1)) is False
    assert ma.has_add_permission(_req(su)) is True


def test_zone_scoped_to_team():
    u1 = _staff_with_all_perms("u1")
    t1, t2 = _teams()
    TeamMembership.objects.create(user=u1, team=t1)
    z1 = Zone.objects.create(team=t1, name="z1")
    Zone.objects.create(team=t2, name="z2")

    za = dj_admin.site._registry[Zone]
    assert list(za.get_queryset(_req(u1))) == [z1]
    z_foreign = Zone.objects.get(name="z2")
    assert za.has_change_permission(_req(u1), z_foreign) is False


def test_zone_add_form_prefills_team_for_single_team_lead():
    from django.test import Client
    from django.urls import reverse

    lead = _staff_with_all_perms("lead10")
    team = Team.objects.create(trigger="hh", internal_channel_id="C12", created_by="x")
    TeamMembership.objects.create(user=lead, team=team)

    c = Client()
    c.force_login(lead)
    resp = c.get(reverse("admin:core_zone_add"))
    assert resp.status_code == 200
    form = resp.context["adminform"].form
    assert str(form.initial.get("team")) == str(team.id)


def test_intake_path_add_form_prefills_team_for_single_team_lead():
    from django.test import Client
    from django.urls import reverse

    lead = _staff_with_all_perms("lead10d")
    team = Team.objects.create(trigger="mm", internal_channel_id="C17", created_by="x")
    TeamMembership.objects.create(user=lead, team=team)

    c = Client()
    c.force_login(lead)
    resp = c.get(reverse("admin:core_intakepath_add"))
    assert resp.status_code == 200
    form = resp.context["adminform"].form
    assert str(form.initial.get("team")) == str(team.id)


def test_zone_add_form_does_not_prefill_team_for_multi_team_lead():
    from django.test import Client
    from django.urls import reverse

    lead = _staff_with_all_perms("lead10b")
    t1 = Team.objects.create(trigger="ii", internal_channel_id="C13", created_by="x")
    t2 = Team.objects.create(trigger="jj", internal_channel_id="C14", created_by="x")
    TeamMembership.objects.create(user=lead, team=t1)
    TeamMembership.objects.create(user=lead, team=t2)

    c = Client()
    c.force_login(lead)
    resp = c.get(reverse("admin:core_zone_add"))
    assert resp.status_code == 200
    form = resp.context["adminform"].form
    assert not form.initial.get("team")


def test_zone_add_form_explicit_query_team_wins_over_single_team_default():
    from django.test import Client
    from django.urls import reverse

    lead = _staff_with_all_perms("lead10c")
    t1 = Team.objects.create(trigger="kk", internal_channel_id="C15", created_by="x")
    TeamMembership.objects.create(user=lead, team=t1)

    c = Client()
    c.force_login(lead)
    resp = c.get(reverse("admin:core_zone_add"), {"team": t1.id})
    assert resp.status_code == 200
    form = resp.context["adminform"].form
    assert str(form.initial.get("team")) == str(t1.id)


def test_zone_add_form_no_default_for_superuser_with_no_teams():
    """Do not guess a team for a superuser whose access is role-based."""
    from django.test import Client
    from django.urls import reverse

    su = User.objects.create_superuser("su10", "su10@example.org", "x")
    Team.objects.create(trigger="nn", internal_channel_id="C18", created_by="x")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_zone_add"))
    assert resp.status_code == 200
    form = resp.context["adminform"].form
    assert not form.initial.get("team")


def test_superuser_sees_everything():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t1, t2 = _teams()
    ma = dj_admin.site._registry[Team]
    assert set(ma.get_queryset(_req(su))) == {t1, t2}


def test_botsettings_superuser_only():
    u1 = _staff_with_all_perms("u1")
    su = User.objects.create_superuser("su", "su@example.org", "x")
    bsa = dj_admin.site._registry[BotSettings]
    assert bsa.has_view_permission(_req(u1)) is False
    assert bsa.has_module_permission(_req(u1)) is False
    assert bsa.has_view_permission(_req(su)) is True
    assert bsa.has_delete_permission(_req(su)) is False


def test_team_membership_superuser_only():
    u1 = _staff_with_all_perms("u1")
    tma = dj_admin.site._registry[TeamMembership]
    assert tma.has_module_permission(_req(u1)) is False


def test_request_admin_queryset_select_related_avoids_n_plus_1():
    """Keep request-list query count constant while displaying team and zone."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t1, t2 = _teams()
    z1 = Zone.objects.create(team=t1, name="z1")

    def _make(n, team, zone=None):
        for i in range(n):
            Request.objects.create(
                team=team,
                zone=zone,
                source_channel_id=f"CSRC{team.pk}",
                source_root_ts=f"{100 + i}.0",
                source_invocation_ts=f"{100 + i}.0",
                author_user_id="U1",
                question_text="q",
                status=RequestStatus.OPEN,
            )

    ra = dj_admin.site._registry[Request]

    _make(2, t1, z1)
    with CaptureQueriesContext(connection) as ctx_small:
        [(r.team, r.zone) for r in ra.get_queryset(_req(su))]
    small_count = len(ctx_small.captured_queries)

    _make(8, t2)
    with CaptureQueriesContext(connection) as ctx_big:
        [(r.team, r.zone) for r in ra.get_queryset(_req(su))]
    big_count = len(ctx_big.captured_queries)

    # Related-object loading keeps query count independent of result count.
    assert big_count == small_count


def test_mirror_event_admin_queryset_select_related_avoids_n_plus_1():
    """Avoid one request query per mirror-event row in the admin list."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t1, _t2 = _teams()
    req1 = Request.objects.create(
        team=t1, source_channel_id="C_SRC", source_root_ts="1.0",
        source_invocation_ts="1.0", author_user_id="U1", question_text="q",
        status=RequestStatus.OPEN,
    )
    req2 = Request.objects.create(
        team=t1, source_channel_id="C_SRC", source_root_ts="2.0",
        source_invocation_ts="2.0", author_user_id="U1", question_text="q",
        status=RequestStatus.OPEN,
    )
    for i in range(5):
        MirrorEvent.objects.create(
            request=req1, direction=MirrorDirection.SOURCE_TO_INTERNAL,
            src_ts=f"10.{i}", dst_ts=f"11.{i}",
        )

    mea = dj_admin.site._registry[MirrorEvent]

    with CaptureQueriesContext(connection) as ctx_small:
        [r.request.team_id for r in mea.get_queryset(_req(su))]
    small_count = len(ctx_small.captured_queries)

    MirrorEvent.objects.create(
        request=req2, direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="20.0", dst_ts="21.0",
    )
    with CaptureQueriesContext(connection) as ctx_big:
        [r.request.team_id for r in mea.get_queryset(_req(su))]
    big_count = len(ctx_big.captured_queries)

    assert big_count == small_count


def test_intake_path_scoped_to_team():
    u1 = _staff_with_all_perms("u1")
    t1, t2 = _teams()
    TeamMembership.objects.create(user=u1, team=t1)
    p1 = IntakePath.objects.create(team=t1, name="p1")
    IntakePath.objects.create(team=t2, name="p2")

    ipa = dj_admin.site._registry[IntakePath]
    assert list(ipa.get_queryset(_req(u1))) == [p1]
    p_foreign = IntakePath.objects.get(name="p2")
    assert ipa.has_change_permission(_req(u1), p_foreign) is False


def test_intake_outcome_log_admin_scoped_and_readonly():
    u1 = _staff_with_all_perms("u1")
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t1, t2 = _teams()
    TeamMembership.objects.create(user=u1, team=t1)
    log1 = IntakeOutcomeLog.objects.create(
        team=t1, outcome_type=ZoneOutcomeType.DUTY_PING, slack_user_id="U1"
    )
    IntakeOutcomeLog.objects.create(
        team=t2, outcome_type=ZoneOutcomeType.STUB_LINK, slack_user_id="U2"
    )

    iola = dj_admin.site._registry[IntakeOutcomeLog]
    assert list(iola.get_queryset(_req(u1))) == [log1]
    # The bot owns outcome logs; administrators cannot create or edit them.
    assert iola.has_add_permission(_req(u1)) is False
    assert iola.has_add_permission(_req(su)) is False
    assert iola.has_change_permission(_req(u1)) is False


def test_intake_outcome_log_hidden_from_app_list_but_reachable():
    """Hide the outcome report from setup navigation while retaining direct access.

    Empty model permissions remove it from the app list without changing scoped
    view permissions; the report remains reachable from analytics.
    """
    su = User.objects.create_superuser("su", "su@example.org", "x")

    iola = dj_admin.site._registry[IntakeOutcomeLog]
    assert iola.get_model_perms(_req(su)) == {}

    app_list = dj_admin.site.get_app_list(_req(su))
    core_app = next(app for app in app_list if app["app_label"] == "core")
    object_names = [m["object_name"] for m in core_app["models"]]
    assert "IntakeOutcomeLog" not in object_names
    # Mirror events remain present exactly once.
    assert object_names.count("MirrorEvent") == 1


def test_zone_inline_fk_dropdowns_have_no_related_widget_icons():
    from core.admin import ZoneInline

    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = Team.objects.create(trigger="ic", internal_channel_id="C_IC", created_by="t")

    inline = ZoneInline(Team, dj_admin.site)
    req = RequestFactory().get(f"/admin/core/team/{team.pk}/change/")
    req.user = su
    req.resolver_match = type("_RM", (), {"kwargs": {"object_id": str(team.pk)}})()

    for field_name in ("duty_calendar", "intake_path"):
        db_field = [
            f for f in inline.model._meta.get_fields() if f.name == field_name
        ][0]
        # Exercise the real rendering entry point, including Django's related
        # widget wrapper, rather than inspecting a bare select field.
        formfield = inline.formfield_for_dbfield(db_field, req)
        assert formfield is not None
        widget = formfield.widget
        assert widget.can_add_related is False
        assert widget.can_change_related is False
        assert widget.can_delete_related is False
        assert widget.can_view_related is False


def test_menu_chapters_have_no_duplicate_labels_or_keys():
    from core.admin_order import MENU_CHAPTERS

    keys = [
        (entry.kind, entry.key) for chapter in MENU_CHAPTERS for entry in chapter.entries
    ]
    assert len(keys) == len(set(keys))
    labels = [str(entry.label) for chapter in MENU_CHAPTERS for entry in chapter.entries]
    assert len(labels) == len(set(labels)), labels


def test_app_list_has_no_duplicate_model_labels():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    app_list = dj_admin.site.get_app_list(_req(su))
    core_app = next(app for app in app_list if app["app_label"] == "core")
    labels = [m["name"] for m in core_app["models"]]
    assert len(labels) == len(set(labels)), labels


def test_app_list_groups_core_models_by_chapter_in_declared_order():
    """Render sidebar entries in chapter order with one heading per chapter."""
    from core.admin_order import MENU_CHAPTERS

    su = User.objects.create_superuser("su", "su@example.org", "x")
    app_list = dj_admin.site.get_app_list(_req(su))
    core_app = next(app for app in app_list if app["app_label"] == "core")
    models = core_app["models"]

    expected_labels = [
        str(entry.label) for chapter in MENU_CHAPTERS for entry in chapter.entries
    ]
    actual_labels = [str(m["name"]) for m in models]
    assert actual_labels == expected_labels

    # The unlabeled first chapter still marks its first entry.
    assert models[0]["chapter"] is None
    assert models[0]["chapter_first"] is True
    assert str(models[0]["name"]) == "Запросы"
    # Each later chapter heading appears immediately before its first entry.
    chapter_labels = [c.label for c in MENU_CHAPTERS if c.label is not None]
    seen_chapter_starts = [str(m["chapter"]) for m in models if m.get("chapter_first") and m["chapter"]]
    assert seen_chapter_starts == [str(c) for c in chapter_labels]
    for m in models:
        assert not str(m["name"])[0].isdigit(), m["name"]  # no cross-chapter numbering


def test_debug_logs_chapter_is_last_and_lists_only_technical_models():
    """Keep operational records together in the final debug-and-logs chapter."""
    debug_chapter = next(c for c in MENU_CHAPTERS if str(c.label) == "Диагностика и журналы")
    assert MENU_CHAPTERS[-1] is debug_chapter
    assert debug_chapter.superuser_only is True
    debug_object_names = {e.model_object_name or e.key for e in debug_chapter.entries}
    assert debug_object_names == {"MirrorEvent", "IntakeOutcomeLog", "ProcessedEvent"}


def test_debug_logs_chapter_visible_to_superuser_at_bottom_of_sidebar():
    from core.admin_order import MENU_CHAPTERS as chapters

    debug_chapter = next(c for c in chapters if str(c.label) == "Диагностика и журналы")
    debug_labels = [str(e.label) for e in debug_chapter.entries]

    su = User.objects.create_superuser("su-dbg", "su-dbg@example.org", "x")
    app_list = dj_admin.site.get_app_list(_req(su))
    core_app = next(app for app in app_list if app["app_label"] == "core")
    names = [str(m["name"]) for m in core_app["models"]]
    assert names[-len(debug_labels):] == debug_labels
    # Only the first item carries the chapter heading.
    debug_items = core_app["models"][-len(debug_labels):]
    assert [bool(m.get("chapter_first")) for m in debug_items] == (
        [True] + [False] * (len(debug_labels) - 1)
    )
    assert str(debug_items[0]["chapter"]) == "Диагностика и журналы"


def test_debug_logs_chapter_hidden_for_non_superuser_even_with_all_perms():
    """Hide the entire debug chapter from non-superusers despite model grants."""
    from core.admin_order import MENU_CHAPTERS as chapters

    debug_chapter = next(c for c in chapters if str(c.label) == "Диагностика и журналы")
    debug_labels = {str(e.label) for e in debug_chapter.entries}

    lead = _staff_with_all_perms("lead11")
    team = Team.objects.create(trigger="ff", internal_channel_id="C11", created_by="x")
    TeamMembership.objects.create(user=lead, team=team)

    app_list = dj_admin.site.get_app_list(_req(lead))
    core_app = next(app for app in app_list if app["app_label"] == "core")
    object_names = {m.get("object_name") for m in core_app["models"]}
    names = {str(m["name"]) for m in core_app["models"]}
    assert "Request" in object_names
    for hidden in ("MirrorEvent", "ProcessedEvent"):
        assert hidden not in object_names
    assert not (debug_labels & names)
    assert "Диагностика и журналы" not in {str(m.get("chapter")) for m in core_app["models"]}


def test_app_list_includes_synthetic_url_entries_for_custom_views():
    """Represent custom admin views as view-only synthetic sidebar entries."""
    from django.urls import reverse

    su = User.objects.create_superuser("su", "su@example.org", "x")
    app_list = dj_admin.site.get_app_list(_req(su))
    core_app = next(app for app in app_list if app["app_label"] == "core")
    by_url = {m["admin_url"]: m for m in core_app["models"] if m.get("admin_url")}

    for url_name in (
        "intake_tree",
        "analytics_team_load",
        "analytics_member_load",
        "core_intakeoutcomelog_changelist",
    ):
        url = reverse(f"admin:{url_name}")
        assert url in by_url, url_name
        assert by_url[url]["view_only"] is True
        assert by_url[url]["add_url"] is None


def test_index_analytics_module_links_to_intake_outcome_log():
    """Link the outcome log once from compact index tools, without duplicate menus."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    from django.test import Client
    from django.urls import reverse

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    body = resp.content.decode("utf-8")
    outcome_log_url = reverse("admin:core_intakeoutcomelog_changelist")
    assert body.count(outcome_log_url) == 1
    tools_start = body.index('id="tools-module"')
    assert outcome_log_url in body[tools_start:]
    # The former expanded setup-section menu is absent.
    assert 'id="setup-guide-module"' not in body


@pytest.mark.parametrize(
    "object_name",
    [
        entry.key
        for chapter in MENU_CHAPTERS
        for entry in chapter.entries
        if entry.kind == "model"
    ],
)
def test_changelist_breadcrumb_matches_menu_chapter(object_name):
    """Every model changelist breadcrumb shows its declared menu chapter."""
    from django.test import Client
    from django.urls import reverse

    from core.admin_order import chapter_label_for_model

    su = User.objects.create_superuser(f"su-{object_name.lower()}", f"{object_name.lower()}@example.org", "x")
    c = Client()
    c.force_login(su)
    url = reverse(f"admin:core_{object_name.lower()}_changelist")
    resp = c.get(url, follow=True)
    assert resp.status_code == 200, object_name
    body = resp.content.decode("utf-8")
    crumbs_match = re.search(r'<div class="breadcrumbs">(.*?)</div>', body, re.S)
    assert crumbs_match is not None, f"{object_name}: no breadcrumbs block"
    crumbs_html = crumbs_match.group(1)
    expected_chapter = str(chapter_label_for_model(object_name))
    assert f">{expected_chapter}<" in crumbs_html, (object_name, expected_chapter, crumbs_html)
    assert "Portal" not in crumbs_html, (object_name, crumbs_html)


def test_intake_outcome_log_changelist_breadcrumb_shows_debug_logs_not_other():
    """A synthetic outcome-log entry still resolves the debug chapter breadcrumb."""
    from django.test import Client
    from django.urls import reverse

    su = User.objects.create_superuser("su-iol", "iol@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_intakeoutcomelog_changelist"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    crumbs_match = re.search(r'<div class="breadcrumbs">(.*?)</div>', body, re.S)
    assert crumbs_match is not None
    crumbs_html = crumbs_match.group(1)
    assert ">Диагностика и журналы<" in crumbs_html
    assert ">Прочее<" not in crumbs_html
    assert "Portal" not in crumbs_html


def test_botsettings_change_form_breadcrumb_uses_settings_chapter_not_portal():
    """The settings change form breadcrumb uses its chapter rather than app label."""
    from django.test import Client
    from django.urls import reverse

    su = User.objects.create_superuser("su-bs", "bs@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_botsettings_changelist"), follow=True)
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Настройки бота" not in body
    crumbs_match = re.search(r'<div class="breadcrumbs">(.*?)</div>', body, re.S)
    assert crumbs_match is not None
    crumbs_html = crumbs_match.group(1)
    assert ">Настройки<" in crumbs_html
    assert "Portal" not in crumbs_html
    assert "Общие настройки бота" in crumbs_html


def test_mirror_event_verbose_name_matches_menu_label():
    """Mirror-event singular and plural labels match the read-only menu entry."""
    from django.test import Client
    from django.urls import reverse

    from core.models import MirrorEvent

    assert str(MirrorEvent._meta.verbose_name) == "Зеркало"
    assert str(MirrorEvent._meta.verbose_name_plural) == "Зеркало"

    su = User.objects.create_superuser("su-me", "me@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_mirrorevent_changelist"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Зеркальные события" not in body
    assert "Зеркальное событие" not in body


def test_team_change_form_object_tools_survive_change_form_template_rewrite():
    """Team object tools survive the shared change-form template override."""
    from django.test import Client
    from django.urls import reverse

    from core.models import Team

    su = User.objects.create_superuser("su-team", "team@example.org", "x")
    team = Team.objects.create(trigger="brd", internal_channel_id="C_BRD", created_by="t")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_team_change", args=[team.pk]))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Check connection" in body or "Проверить связь" in body
    assert "Form preview" in body or "Предпросмотр анкеты" in body
    crumbs_match = re.search(r'<div class="breadcrumbs">(.*?)</div>', body, re.S)
    assert crumbs_match is not None
    assert "Portal" not in crumbs_match.group(1)


def test_index_has_no_recent_actions_module():
    """Remove the recent-actions module because object history remains available."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    from django.test import Client
    from django.urls import reverse

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    body = resp.content.decode("utf-8")
    assert 'id="recent-actions-module"' not in body
    assert "Recent actions" not in body


def test_index_analytics_uses_canonical_task_directory():
    """Keep all analytics links in one index module separate from workflow tools."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    from django.test import Client
    from django.urls import reverse

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    body = resp.content.decode("utf-8")
    assert 'id="analytics-module"' not in body
    assert "More analytics" not in body
    assert "Ещё аналитика" not in body
    analytics_start = body.index('id="tools-module"')
    analytics_body = body[analytics_start:]
    for url_name in (
        "analytics_team_load",
        "analytics_member_load",
        "core_intakeoutcomelog_changelist",
    ):
        assert reverse(f"admin:{url_name}") in analytics_body


def test_setup_checklist_has_no_optional_steps():
    """The onboarding checklist contains four required steps and no optional ones."""
    from core.dashboards import setup_checklist

    su = User.objects.create_superuser("su", "su@example.org", "x")
    checklist = setup_checklist(su)
    assert checklist["optional"] == []
    assert [s["key"] for s in checklist["required"]] == [
        "team",
        "schema",
        "duty",
        "bot_tested",
    ]
    assert [s["number"] for s in checklist["steps"]] == [1, 2, 3, 4]


def test_setup_checklist_schema_and_duty_steps_link_to_their_chapters():
    """Checklist steps link to their unified chapter pages rather than hidden lists."""
    from django.urls import reverse

    from core.dashboards import setup_checklist

    su = User.objects.create_superuser("su", "su@example.org", "x")
    checklist = setup_checklist(su)
    by_key = {s["key"]: s for s in checklist["steps"]}
    assert by_key["team"]["url"] == reverse("admin:teams")
    assert by_key["schema"]["url"] == reverse("admin:intake_tree")
    assert by_key["duty"]["url"] == reverse("admin:duty_page")


def test_intake_path_zone_template_hidden_from_app_list_but_reachable():
    """Hide intake configuration models from navigation while retaining direct access."""
    from core.models import IntakeTemplate

    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = Team.objects.create(trigger="dd", internal_channel_id="C4", created_by="x")
    path = IntakePath.objects.create(team=team, name="P")

    for model in (IntakePath, Zone, IntakeTemplate):
        model_admin = dj_admin.site._registry[model]
        assert model_admin.get_model_perms(_req(su)) == {}

    app_list = dj_admin.site.get_app_list(_req(su))
    core_app = next(app for app in app_list if app["app_label"] == "core")
    object_names = [m["object_name"] for m in core_app["models"]]
    for hidden in ("IntakePath", "Zone", "IntakeTemplate"):
        assert hidden not in object_names
    # Unrelated models remain visible despite the targeted navigation changes.
    assert "view-teams" in object_names
    assert "Team" not in object_names

    from django.test import Client
    from django.urls import reverse

    c = Client()
    c.force_login(su)
    for url_name in (
        "admin:core_intakepath_changelist",
        "admin:core_intakepath_change",
        "admin:core_zone_changelist",
        "admin:core_intaketemplate_changelist",
    ):
        if url_name == "admin:core_intakepath_change":
            url = reverse(url_name, args=[path.pk])
        else:
            url = reverse(url_name)
        resp = c.get(url)
        assert resp.status_code == 200, url_name


def test_users_and_groups_hidden_for_non_superuser_visible_for_superuser():
    """Show auth administration only to superusers and after the core app."""
    from django.contrib.auth.models import Group

    su = User.objects.create_superuser("su", "su@example.org", "x")
    lead = _staff_with_all_perms("lead9")

    app_list_su = dj_admin.site.get_app_list(_req(su))
    app_labels_su = [a["app_label"] for a in app_list_su]
    assert app_labels_su.index("core") < app_labels_su.index("auth")
    auth_app_su = next((a for a in app_list_su if a["app_label"] == "auth"), None)
    assert auth_app_su is not None
    su_model_names = {m["object_name"] for m in auth_app_su["models"]}
    assert {"User", "Group"} <= su_model_names

    app_list_lead = dj_admin.site.get_app_list(_req(lead))
    auth_app_lead = next((a for a in app_list_lead if a["app_label"] == "auth"), None)
    assert auth_app_lead is None

    user_admin = dj_admin.site._registry[User]
    group_admin = dj_admin.site._registry[Group]
    assert user_admin.has_module_permission(_req(lead)) is False
    assert group_admin.has_module_permission(_req(lead)) is False
    assert user_admin.has_module_permission(_req(su)) is True
    assert group_admin.has_module_permission(_req(su)) is True


@pytest.mark.parametrize("model", [Request, MirrorEvent])
def test_changelist_heading_names_task_without_change_instruction(model):
    from django.test import Client
    from django.urls import reverse

    user = User.objects.create_superuser("heading-owner", "heading@example.test", "x")
    client = Client()
    client.force_login(user)
    response = client.get(reverse(f"admin:core_{model._meta.model_name}_changelist"))
    assert response.status_code == 200
    headings = re.findall(r"<h1[^>]*>(.*?)</h1>", response.content.decode(), re.S)
    assert headings == [str(model._meta.verbose_name_plural).capitalize()]


@pytest.mark.parametrize("can_view_team", [False, True])
def test_home_teams_link_requires_team_section_permission(can_view_team):
    from django.test import Client
    from django.urls import reverse

    user = User.objects.create_user("request-operator", password="x", is_staff=True)
    user.user_permissions.add(Permission.objects.get(codename="view_request", content_type__app_label="core"))
    if can_view_team:
        user.user_permissions.add(Permission.objects.get(codename="view_team", content_type__app_label="core"))
    team = Team.objects.create(trigger="menu-role", internal_channel_id="C_MENU_ROLE", created_by="test")
    TeamMembership.objects.create(team=team, user=user)
    client = Client()
    client.force_login(user)
    response = client.get(reverse("admin:index"))
    assert response.status_code == 200
    body = response.content.decode()
    assert (reverse("admin:teams") in body) is can_view_team
    assert reverse("admin:core_request_changelist") in body


@pytest.mark.parametrize("actions_enabled", [True, False])
def test_request_changelist_selection_contract_through_full_http(monkeypatch, actions_enabled):
    from django.test import Client
    from django.urls import reverse

    if actions_enabled:
        user = User.objects.create_superuser("select-owner", "select@example.test", "x")
    else:
        user = User.objects.create_user("readonly-operator", password="x", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="view_request", content_type__app_label="core"))
        # Exercise Django's supported action-disabled configuration with a
        # read-only operator, through the actual inclusion-template boundary.
        monkeypatch.setattr(dj_admin.site._registry[Request], "actions", None)
    team = Team.objects.create(trigger="selection", internal_channel_id="C_SELECTION", created_by="test")
    TeamMembership.objects.create(team=team, user=user)
    item = Request.objects.create(
        team=team, source_channel_id="C_SELECTION", source_root_ts="1.0", source_invocation_ts="1.0",
        author_user_id="U_SELECTION", question_text="selection export evidence",
    )
    client = Client()
    client.force_login(user)
    url = reverse("admin:core_request_changelist")
    response = client.get(url)
    assert response.status_code == 200
    body = response.content.decode()
    assert ('id="action-toggle"' in body) is actions_enabled
    assert body.count('id="action-toggle"') == int(actions_enabled)
    sortbar = re.search(r'<div class="scb-sortbar"[^>]*>(.*?)</div>', body, re.S).group(1)
    select_all = re.search(r'<label[^>]*for="action-toggle"[^>]*>(.*?)</label>', sortbar, re.S)
    assert bool(select_all) is actions_enabled
    if actions_enabled:
        from django.utils.translation import gettext

        assert 'id="action-toggle"' in select_all.group(1)
        assert gettext("Select all objects on this page for an action") in select_all.group(1)
    table_head = re.search(r'<thead[^>]*>(.*?)</thead>', body, re.S).group(1)
    assert 'id="action-toggle"' not in table_head
    assert body.count('class="action-select"') == int(actions_enabled)
    assert ('name="index"' in body) is actions_enabled
    assert ('name="action"' in body) is actions_enabled
    if actions_enabled:
        exported = client.post(url, {
            "action": "export_requests_csv", "index": "0", "select_across": "0", "_selected_action": str(item.pk),
        })
        assert exported.status_code == 200
        assert exported["Content-Type"].startswith("text/csv")
        assert "selection export evidence" in exported.content.decode("utf-8-sig")
