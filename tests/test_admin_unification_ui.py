from django.template.loader import render_to_string
from core.admin_order import build_menu_models


def test_operational_requests_are_visible_and_raw_team_configuration_is_not():
    models = [
        {"object_name": name, "name": name, "admin_url": "/admin/" + name + "/"}
        for name in (
            "Request",
            "Team",
            "TeamMembership",
            "TeamGroupMembership",
            "TeamAdmin",
            "MirrorEvent",
            "ProcessedEvent",
        )
    ]
    menu = build_menu_models(models, is_superuser=False)
    names = [item["object_name"] for item in menu]
    assert "Request" in names
    assert "view-teams" in names
    assert not {
        "Team",
        "TeamMembership",
        "TeamGroupMembership",
        "TeamAdmin",
        "MirrorEvent",
        "ProcessedEvent",
        "view-team_access",
    }.intersection(names)


def test_access_is_single_superuser_destination_and_technical_logs_are_separate():
    menu = build_menu_models([], is_superuser=True)
    assert sum(item["object_name"] == "view-team_access" for item in menu) == 1
    assert menu[-1]["object_name"] == "view-core_intakeoutcomelog_changelist"


def test_main_directory_omits_raw_auth_links():
    html = render_to_string(
        "admin/app_list.html",
        {
            "app_list": [
                {
                    "app_label": "auth",
                    "app_url": "/admin/auth/",
                    "name": "Auth",
                    "models": [{"name": "Users", "object_name": "User", "admin_url": "/admin/auth/user/"}],
                }
            ]
        },
    )
    assert "/admin/auth/user/" not in html


def test_empty_request_list_explains_filter_recovery():
    html = render_to_string("admin/core/request/change_list_results.html", {"results": []})
    assert "scb-empty-state" in html
    assert "фильтры" in html


def test_access_starts_settings_chapter_after_analytics():
    menu = build_menu_models([], is_superuser=True)
    access = next(item for item in menu if item["object_name"] == "view-team_access")
    assert str(access["chapter"]) == "Настройки"
    assert access["chapter_first"] is True


def test_empty_states_use_english_when_english_is_selected():
    from django.utils.translation import override

    with override("en"):
        for template in ("admin/change_list_results.html", "admin/core/request/change_list_results.html"):
            html = render_to_string(template, {"results": []})
            assert "No records found." in html
            if template == "admin/change_list_results.html":
                assert "Check your search and filters." in html
            else:
                assert "Check the search query and filters." in html
            assert "Записей нет" not in html


def test_sidebar_includes_native_quick_filter_control():
    html = render_to_string("admin/nav_sidebar.html", {"available_apps": []})
    assert 'type="search" id="nav-filter"' in html
    assert "aria-label=" in html


def test_action_bars_preserve_native_javascript_and_submit_contract():
    from django.contrib.admin.helpers import ActionForm

    for count in (1, 2, 4):
        form = ActionForm()
        form.fields["action"].choices = [("", "---------")] + [
            (f"action_{index}", f"Action {index}") for index in range(count)
        ]
        html = render_to_string("admin/actions.html", {"action_form": form, "action_index": 0})
        assert 'name="index"' in html
        assert 'name="action"' in html
        assert 'type="submit"' in html
        assert 'name="index" value="0"' in html
        assert '<input type="hidden" name="index"' not in html
