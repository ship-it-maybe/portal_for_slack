"""Rendered controls must describe their scope and respect read-only access."""

from datetime import date
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Permission, User
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import override

from core.models import IntakePath, Request, Team, TeamMembership, Zone


def test_login_does_not_claim_live_bot_health():
    """A reachable login page is not evidence of the Slack connection."""
    with override("en"):
        html = render_to_string("admin/login.html", {})
    assert ">ONLINE<" not in html


def test_readonly_schedule_has_no_assignment_or_delete_controls():
    """Viewing shifts must not invite actions that will only return 403."""
    context = {
        "team": SimpleNamespace(id=1),
        "matrix": {
            "roles": ["support"],
            "rows": [{"date": date(2026, 11, 17), "cells": {"support": {"display": "Anna"}}}],
        },
        "can_manage_duty": False,
        "can_change_member": False,
    }
    html = render_to_string("admin/analytics/_duty_matrix.html", context)
    assert "Anna" in html
    assert '<form method="post"' not in html


def test_team_routing_does_not_offer_system_wide_import():
    """A team schema page cannot disguise an all-team import as a local operation."""
    html = render_to_string("admin/analytics/intake_tree.html", {
        "preview_team": SimpleNamespace(id=1, pk=1), "is_empty": True,
        "user": SimpleNamespace(is_superuser=True), "active_tab": "build",
    })
    assert reverse("admin:config_import") not in html


def test_language_switch_preserves_the_current_team_and_filters():
    """Switching language should not reset the task the user is performing."""
    with override("en"):
        html = render_to_string("admin/base_site.html", {
            "has_permission": True,
            "user": SimpleNamespace(is_active=True, is_staff=True, is_anonymous=False),
            "request": SimpleNamespace(
                path="/admin/intake-tree/", get_full_path=lambda: "/admin/intake-tree/?team=2&tab=preview"),
        })
    assert 'name="next" value="/admin/intake-tree/?team=2&amp;tab=preview"' in html


@pytest.mark.django_db
@pytest.mark.parametrize("can_edit_topic", [False, True])
def test_routing_controls_match_the_endpoint_permissions(client, can_edit_topic):
    user = User.objects.create_user("routing-reader", is_staff=True)
    if can_edit_topic:
        user.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="change_zone"))
    team = Team.objects.create(trigger="reader", internal_channel_id="C_READER", created_by="test")
    TeamMembership.objects.create(team=team, user=user)
    path = IntakePath.objects.create(team=team, name="Question")
    topic = Zone.objects.create(team=team, intake_path=path, name="Help")
    client.force_login(user)
    response = client.get(reverse("admin:intake_tree"), {"team": team.pk})
    assert response.status_code == 200
    html = response.content.decode()
    assert 'action="' + reverse("admin:intake_tree_add_path") + '"' not in html
    assert reverse("admin:intake_tree_toggle_path", args=[path.pk]) not in html
    assert reverse("admin:intake_tree_add_zone", args=[path.pk]) not in html
    assert reverse("admin:intake_schema_import") not in html
    topic_url = reverse("admin:intake_tree_toggle_zone", args=[topic.pk])
    assert (topic_url in html) == can_edit_topic


@pytest.mark.django_db
def test_request_cards_show_real_discussion_links_and_a_single_team_name(client):
    from core.services.slack_permalink import internal_thread_permalink, source_thread_permalink

    user = User.objects.create_superuser("card-owner", "owner@example.test", "x")
    team = Team.objects.create(trigger="cards", internal_channel_id="C_INTERNAL", created_by="test")
    topic = Zone.objects.create(team=team, name="Help")
    request = Request.objects.create(
        team=team, zone=topic, source_channel_id="C_SOURCE", source_root_ts="123.000001",
        source_invocation_ts="123.000002", internal_thread_ts="124.000001", author_user_id="U_TEST",
    )
    client.force_login(user)
    response = client.get(reverse("admin:core_request_changelist"))
    assert response.status_code == 200
    from django.utils.html import escape

    html = response.content.decode()
    assert f'href="{escape(source_thread_permalink(request))}"' in html
    assert f'href="{escape(internal_thread_permalink(request))}"' in html
    assert '/ !cards / Help' not in html
