from __future__ import annotations

import re

import pytest
from django.contrib import admin
from django.contrib.auth.models import Group, Permission, User
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from core.models import Team

pytestmark = pytest.mark.django_db


def _visible_text_lower(html: str) -> str:
    """A crude but sufficient HTML → text cleanup for this trap test.

    Strips out what legitimately still contains the word "intake" under the
    "don't touch code/URLs" rule (href/id/name attributes, CSS comments in
    <style>) — the test should catch leaks in VISIBLE text, not markup.
    """
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    html = re.sub(r"<style[^>]*>.*?</style>", " ", html, flags=re.S)
    html = re.sub(r"<script[^>]*>.*?</script>", " ", html, flags=re.S)
    html = re.sub(r"<(\w+)[^>]*>", r"<\1>", html)  # drop tag attributes
    text = re.sub(r"<[^>]+>", " ", html)
    return text.lower()


def _setup_team_and_client() -> tuple[Client, Team]:
    su = User.objects.create_superuser("wording-su", "wording-su@example.org", "x")
    team = Team.objects.create(
        trigger="wording", internal_channel_id="C_WORDING", created_by="t"
    )
    c = Client()
    c.force_login(su)
    return c, team


@pytest.mark.parametrize(
    "lang, accept_language",
    [("ru", None), ("en", "en")],
)
def test_key_admin_pages_have_no_intake_wording_in_visible_text(lang, accept_language):
    c, team = _setup_team_and_client()
    headers = {"HTTP_ACCEPT_LANGUAGE": accept_language} if accept_language else {}

    urls = [
        ("index", reverse("admin:index"), {}),
        ("intake_tree (schema)", reverse("admin:intake_tree"), {"team": team.id}),
        ("intake_schema_import", reverse("admin:intake_schema_import"), {}),
        ("form_preview", reverse("admin:form_preview"), {"team": team.id}),
        (
            "dutyrosterentry_changelist (roster)",
            reverse("admin:core_dutyrosterentry_changelist"),
            {},
        ),
    ]
    for name, url, params in urls:
        # form_preview redirects to the Intake tree (?tab=preview);
        # follow=True checks the final page, not the redirect itself
        # (that's a separate smoke test).
        resp = c.get(url, params, HTTP_HOST="127.0.0.1", follow=True, **headers)
        assert resp.status_code == 200, f"{name} ({lang}) returned {resp.status_code}"
        text = _visible_text_lower(resp.content.decode("utf-8"))
        assert "интейк" not in text, f"{name} ({lang}) exposes an internal routing term."
        assert "intake" not in text, f"{name} ({lang}) leaks «intake» in visible text"


def test_intake_outcome_log_renamed_to_instant_reply():
    c, team = _setup_team_and_client()
    resp = c.get(reverse("admin:index"), HTTP_HOST="127.0.0.1")
    body = resp.content.decode("utf-8")
    assert "Ответы без заявки" in body
    assert "Лог концовок интейка" not in body
    assert "Intake outcome log" not in body

    from core.models import IntakeOutcomeLog

    assert str(IntakeOutcomeLog._meta.verbose_name) == "Ответ без заявки"
    assert str(IntakeOutcomeLog._meta.verbose_name_plural) == "Ответы без заявки"


def test_duty_models_verbose_names_read_naturally():
    c, _ = _setup_team_and_client()

    resp = c.get(reverse("admin:core_dutyrosterentry_changelist"), HTTP_HOST="127.0.0.1")
    assert "Выберите Смена дежурного для изменения" in resp.content.decode("utf-8")

    resp = c.get(reverse("admin:core_dutyrosterentry_add"), HTTP_HOST="127.0.0.1")
    assert "Добавить Смена дежурного" in resp.content.decode("utf-8")

    resp = c.get(reverse("admin:core_dutymember_add"), HTTP_HOST="127.0.0.1")
    body = resp.content.decode("utf-8")
    assert "Добавить Дежурный" in body
    assert "Дежурства: календарь Google" not in body

    # The unified "Duty" page: `DutyCalendar` no longer has its own
    # changelist (the duplicate calendar changelist was removed) — the
    # model's verbose_name is still natural language, but it's checked
    # where this model is actually edited (Team's inline forms), not via
    # its own admin URL, which no longer exists.


def test_sidebar_menu_shows_duty_chapter_header_not_prefix():
    """The sidebar menu has no running prefixes/numbers.

    The unified "Duty" page: "Members"/"Roster"/"Calendars (fallback)" are
    no longer three entries in one chapter — it's a single `duty_page`
    entry ("Duty", an unheaded chapter, same pattern as "Intake tree",
    `core.admin_order`). `DutyMember`/`DutyRosterEntry` remain full models
    (`get_model_perms` → `{}`, see `core/admin.py`), they're just no longer
    in the sidebar — their changelist still works via a direct URL, but its
    breadcrumb falls back to the "Other" chapter (`chapter_label_for_model`)
    since the model is no longer in the `MENU_CHAPTERS` map."""
    c, _ = _setup_team_and_client()
    resp = c.get(reverse("admin:core_dutyrosterentry_changelist"), HTTP_HOST="127.0.0.1")
    body = resp.content.decode("utf-8")
    assert "Дежурства: расписание" not in body
    assert "Дежурства: участники" not in body
    assert "Дежурства: календари Google (фолбэк)" not in body
    sidebar_start = body.index('id="nav-sidebar"')
    sidebar_html = body[sidebar_start:body.index("</nav>", sidebar_start)]
    assert sidebar_html.count(">Дежурства<") == 1
    # The page breadcrumb falls back to "Other" (the model is now outside
    # MENU_CHAPTERS), not "Bot settings"/the old "Duty" chapter.
    assert "Настройка бота" not in body
    breadcrumbs_start = body.index('class="breadcrumbs"')
    breadcrumbs_html = body[breadcrumbs_start:sidebar_start]
    assert ">Прочее<" in breadcrumbs_html


def test_import_page_layout_ru():
    c, _ = _setup_team_and_client()
    resp = c.get(reverse("admin:intake_schema_import"), HTTP_HOST="127.0.0.1")
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")

    assert "<h1>Схема обращений — импорт из таблицы</h1>" in body

    # Breadcrumb is "Intake tree › Import" (a link to intake_tree), not "Analytics".
    crumbs_match = re.search(r'<div class="breadcrumbs">(.*?)</div>', body, re.S)
    assert crumbs_match is not None
    crumbs_html = crumbs_match.group(1)
    assert '<a href="/admin/intake-tree/">Схема обращений</a>' in crumbs_html
    assert "Импорт" in crumbs_html
    assert "Аналитика" not in crumbs_html

    # A single intro paragraph above the form; technical column names removed from the main text.
    assert "Загрузите CSV или вставьте таблицу из Excel/Google Sheets" in body
    assert "path_name" not in body
    assert "zone_name" not in body

    # The endings-recognition help is collapsed under the form in <details>.
    assert '<details class="module">' in body
    assert "Как определяется действие бота" in body
    details_pos = body.index('<details class="module">')
    form_pos = body.index('name="stage" value="preview"')
    assert form_pos < details_pos, "Put the expandable help after the form."


def test_import_page_field_help_texts():
    """`core/dashboards.py` imports `gettext as _` (eager, not `_lazy`) —
    form strings defined at class level freeze in whatever language was
    active when the module was imported (usually RU, `LANGUAGE_CODE`),
    rather than switching per-request like the lazy version. This is an
    existing property of the module (same pattern as `label=_("Team")`
    before this change) — here we're just checking content in the default
    language, not language-switching behavior."""
    from core.dashboards import IntakeSchemaImportForm

    form = IntakeSchemaImportForm(teams_qs=Team.objects.none())
    assert form.fields["csv_file"].help_text in ("", None)
    assert str(form.fields["pasted_text"].help_text) == (
        "Формат вставки (через таб или «;») определяется автоматически."
    )
    assert str(form.fields["pasted_text"].label) == "Или вставьте из таблицы"


def test_group_permissions_widget_scoped_to_core_and_user_view():
    """Checks both the widget itself (rendering the Group add form) and the
    queryset underneath it (`_SuperuserOnlyGroupAdmin.formfield_for_manytomany`)
    — the render catches a template regression, the queryset catches a
    filter regression."""
    c, _ = _setup_team_and_client()
    resp = c.get(reverse("admin:auth_group_add"), HTTP_HOST="127.0.0.1")
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")

    # System models (logentry/contenttype/session/permission) don't show up.
    assert "logentry" not in body.lower()
    assert "content type" not in body.lower()
    assert "session" not in body.lower()
    assert "can add permission" not in body.lower()
    assert "| can add group</option>" not in body.lower()
    # auth.user — view only, other actions are hidden.
    assert "can add user" not in body.lower()
    assert "can delete user" not in body.lower()

    from core.admin import _SuperuserOnlyGroupAdmin

    ma = _SuperuserOnlyGroupAdmin(Group, admin.site)
    field = Group._meta.get_field("permissions")
    formfield = ma.formfield_for_manytomany(field, request=None)
    qs = formfield.queryset
    app_labels = set(qs.values_list("content_type__app_label", flat=True).distinct())
    assert app_labels == {"core", "auth"}

    auth_perms = qs.filter(content_type__app_label="auth")
    assert set(auth_perms.values_list("codename", flat=True)) == {"view_user"}
    assert not qs.filter(
        content_type__app_label__in=("contenttypes", "sessions", "admin")
    ).exists()


def test_ensure_default_groups_command_is_idempotent():
    call_command("ensure_default_groups")
    lead = Group.objects.get(name="Team lead")
    observer = Group.objects.get(name="Observer")

    lead_codenames = set(lead.permissions.values_list("codename", flat=True))
    assert "add_team" in lead_codenames
    assert "change_team" in lead_codenames
    assert "view_team" in lead_codenames
    assert not any(cn.endswith("_botsettings") for cn in lead_codenames)
    assert not any(cn.endswith("_teammembership") for cn in lead_codenames)
    # duty_page_clear_cell_view/duty_page_purge_past_view (core/dashboards.py)
    # require core.delete_dutyrosterentry — without it, a regular lead got a
    # 403 on the legitimate "clear duty officer from a cell" action. A
    # targeted addition (not a blanket delete on all of _OPERATIONAL_MODELS
    # — see the comment on _LEAD_EXTRA_CODENAMES in ensure_default_groups.py).
    assert "delete_dutyrosterentry" in lead_codenames
    assert not any(
        cn.startswith("delete_") and cn != "delete_dutyrosterentry" for cn in lead_codenames
    )

    observer_codenames = set(observer.permissions.values_list("codename", flat=True))
    assert all(cn.startswith("view_") for cn in observer_codenames)
    assert "view_dutyrosterentry" in observer_codenames

    # Idempotency: a repeat run doesn't duplicate groups/permissions.
    lead_perm_count = lead.permissions.count()
    call_command("ensure_default_groups")
    lead.refresh_from_db()
    assert Group.objects.filter(name="Team lead").count() == 1
    assert lead.permissions.count() == lead_perm_count


def test_group_permission_management_is_additive_not_replace():
    """`permissions.add` (not `.set`): a preset permission removed by hand
    comes back on a repeat run (the command guarantees a MINIMUM set) — but
    a permission beyond the preset, added manually by a superuser, is left
    untouched by a rerun."""
    call_command("ensure_default_groups")
    lead = Group.objects.get(name="Team lead")

    preset_perm = Permission.objects.get(content_type__app_label="core", codename="view_zone")
    lead.permissions.remove(preset_perm)
    assert not lead.permissions.filter(pk=preset_perm.pk).exists()

    # "delete" is only in the preset for dutyrosterentry — for other
    # operational models (including zone) it isn't, making it a good
    # candidate for "a permission beyond the preset".
    extra_perm = Permission.objects.get(content_type__app_label="core", codename="delete_zone")
    lead.permissions.add(extra_perm)

    call_command("ensure_default_groups")
    lead.refresh_from_db()
    # The preset permission came back — the command guarantees a minimum set.
    assert lead.permissions.filter(pk=preset_perm.pk).exists()
    # The permission beyond the preset stayed — a rerun doesn't "reset" the set.
    assert lead.permissions.filter(pk=extra_perm.pk).exists()
