"""HTTP-level tests for the setup pages.

Connectivity check: an admin view with a button, POST + CSRF makes live
calls (mocked here), GET renders the form, other methods get 405. Row-level
access follows the same pattern as the dashboards (`analytics.scoped_teams`).

The removed channel-picker API must no longer reach Slack.

Mocking pattern — `unittest.mock.patch` on `core.slack_client.slack_client`,
same as `tests/test_slack_setup_check.py`/`tests/test_ops_notify.py`.
"""

from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

from core.models import Team, TeamMembership

pytestmark = pytest.mark.django_db


def _team(trigger):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_{trigger}", created_by="t"
    )


def test_connectivity_check_get_renders_form():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team("aa")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:connectivity_check", args=[t.id]))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Проверка связи" in body
    assert "Проверить связь" in body


@patch("core.slack_client.slack_client")
def test_connectivity_check_post_happy_path(mock_client):
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team("aa")
    mock_client.auth_test.return_value = {"user": "portal-for-slack"}
    mock_client.conversations_info.return_value = {
        "channel": {"name": "aa-internal", "is_member": True}
    }

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:connectivity_check", args=[t.id]))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "portal-for-slack" in body
    assert "приглашён" in body
    assert "Вернуться к настройке" in body


@patch("core.slack_client.slack_client")
def test_connectivity_check_post_bot_not_invited(mock_client):
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team("aa")
    mock_client.auth_test.return_value = {"user": "portal-for-slack"}
    mock_client.conversations_info.return_value = {
        "channel": {"name": "aa-internal", "is_member": False}
    }

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:connectivity_check", args=[t.id]))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "/invite" in body


def test_connectivity_check_get_does_not_run_the_check():
    # GET on the same URL — renders the form (button) without running the check.
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team("aa")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:connectivity_check", args=[t.id]))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "✓" not in body  # the result checkmark isn't rendered without a POST


def test_connectivity_check_put_is_405():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team("aa")
    c = Client()
    c.force_login(su)
    resp = c.put(reverse("admin:connectivity_check", args=[t.id]))
    assert resp.status_code == 405


def test_connectivity_check_post_without_csrf_token_rejected():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team("aa")
    # enforce_csrf_checks=True — the test client disables CSRF by default,
    # here we explicitly enable it to verify the view is actually protected.
    c = Client(enforce_csrf_checks=True)
    c.force_login(su)
    resp = c.post(reverse("admin:connectivity_check", args=[t.id]))
    assert resp.status_code == 403


def test_connectivity_check_requires_staff_login():
    t = _team("aa")
    c = Client()
    resp = c.get(reverse("admin:connectivity_check", args=[t.id]))
    assert resp.status_code in (301, 302)
    assert "/admin/login" in resp.url


def test_connectivity_check_scoped_lead_cannot_check_foreign_team():
    u = User.objects.create_user("lead", password="x", is_staff=True)
    t_own = _team("aa")
    t_foreign = _team("bb")
    TeamMembership.objects.create(user=u, team=t_own)

    c = Client()
    c.force_login(u)
    resp = c.get(reverse("admin:connectivity_check", args=[t_foreign.id]))
    assert resp.status_code == 404

    resp_own = c.get(reverse("admin:connectivity_check", args=[t_own.id]))
    assert resp_own.status_code == 200


def test_removed_channel_picker_endpoint_never_calls_slack():
    """Evidence: the removed Team picker had no caller; its API must disappear too.

    A stale URL must not enumerate public/private Slack channels, even for an owner.
    """
    su = User.objects.create_superuser("su", "su@example.org", "x")
    client = Client()
    client.force_login(su)
    with patch("core.slack_client.slack_client") as slack:
        response = client.get("/admin/channel-search/", {"q": "alpha"})
    assert response.status_code == 404
    slack.conversations_list.assert_not_called()


def test_team_add_form_has_no_channel_picker_widget():
    """The channel-search-by-name widget ("Find channel by name…", inline
    <script> + fetch against `admin:channel_search`) didn't actually work and
    was cut entirely — the Team form no longer renders it for either
    superuser or lead. Manual ID entry (the `internal_channel_id` field's
    help_text) remains the only path.

    Evidence: core/admin.py (TeamModelAdmin.fieldsets/get_fieldsets).
    """
    su = User.objects.create_superuser("su", "su@example.org", "x")

    c_su = Client()
    c_su.force_login(su)
    resp_su = c_su.get(reverse("admin:core_team_add"))
    html_su = resp_su.content.decode()
    assert "Найти канал по имени" not in html_su
    assert "channel-search" not in html_su
    # A plain one-line hint remains in place of the broken search.
    assert "Введите ID канала команды в Slack" in html_su

    lead = User.objects.create_user("lead2", password="x", is_staff=True)
    c_lead = Client()
    c_lead.force_login(lead)
    resp_lead = c_lead.get(reverse("admin:core_team_add"))
    # A lead has no add permission on Team (superuser only) → 403; either
    # way the search string must not be in the response.
    assert "Найти канал по имени" not in resp_lead.content.decode()


def test_team_selection_survives_round_trip_and_revocation(client):
    """All links carry the chosen team. Another tab never retargets a saved form."""
    from django.contrib.auth.models import Permission
    from core.models import IntakePath, Request, Zone

    lead = User.objects.create_user("nav-lead", is_staff=True)
    lead.user_permissions.set(Permission.objects.filter(
        content_type__app_label="core",
        codename__in=["change_team", "view_request", "add_intakepath"],
    ))
    first, chosen, foreign = _team("aaa"), _team("zzz"), _team("private")
    TeamMembership.objects.create(user=lead, team=first)
    grant = TeamMembership.objects.create(user=lead, team=chosen)
    for t in (first, chosen, foreign):
        zone = Zone.objects.create(team=t, name=f"topic-{t.pk}")
        Request.objects.create(
            team=t, author_user_id="U1", source_root_ts=f"{t.pk}.1", source_channel_id="C1", zone=zone,
        )
    client.force_login(lead)
    home = f"{reverse('admin:index')}?team={chosen.pk}"
    requests = reverse("admin:core_request_changelist")
    for page in ("teams", "intake_tree", "duty_page", "index"):
        response = client.get(reverse(f"admin:{page}"), {"team": chosen.pk})
        assert response.status_code == 200
        body = response.content.decode()
        assert f'id="site-name"><a href="{home}"' in body
        if page != "index":
            assert body.count(f'href="{home}"') >= 2  # logo + breadcrumb
        assert f'href="{requests}?team__id__exact={chosen.pk}"' in body
    listing = client.get(requests, {"team__id__exact": chosen.pk})
    assert list(listing.context["cl"].queryset.values_list("team_id", flat=True)) == [chosen.pk]
    assert f'id="site-name"><a href="{home}"' in listing.content.decode()
    assert foreign.trigger not in listing.content.decode()
    assert f"topic-{foreign.pk}" not in listing.content.decode()
    assert f"topic-{first.pk}" in listing.content.decode()

    # A second tab is on first. The old form is still pinned to chosen.
    client.get(reverse("admin:teams"), {"team": first.pk})
    url = reverse("admin:intake_tree_add_path")
    assert client.post(url, {"team": chosen.pk, "name": "Pinned"}).status_code == 302
    assert IntakePath.objects.get(name="Pinned").team == chosen
    grant.delete()
    assert client.post(url, {"team": chosen.pk, "name": "Revoked"}).status_code == 404
    assert not IntakePath.objects.filter(name="Revoked").exists()
    for page in ("teams", "intake_tree", "duty_page", "index"):
        assert client.get(reverse(f"admin:{page}"), {"team": chosen.pk}).status_code == 404
    assert client.get(reverse("admin:duty_page")).context["team"] == first


@pytest.mark.parametrize("raw", ["²", "0", "-1", "9999999999999999999999", "1&team=2"])
def test_invalid_explicit_team_never_falls_back_to_editing_the_first(client, raw):
    client.force_login(User.objects.create_superuser("test-nav"))
    _team("aaa")
    for page in ("teams", "intake_tree", "duty_page", "index", "team_access", "intake_schema_import"):
        assert client.get(reverse(f"admin:{page}"), {"team": raw}).status_code == 404


def test_advanced_links_and_request_card_remember_scoped_team(client):
    from core.models import Request

    client.force_login(User.objects.create_superuser("nav-admin"))
    _team("aaa")
    t = _team("zzz")
    req = Request.objects.create(team=t, source_root_ts="1.1", source_channel_id="C1", author_user_id="U1")
    home = f"{reverse('admin:index')}?team={t.pk}"
    for path, params in [
        (reverse("admin:connectivity_check", args=(t.pk,)), {}),
        (reverse("admin:core_team_change", args=(t.pk,)), {"return_to_team": 1}),
        (reverse("admin:core_request_change", args=(req.pk,)), {
            "_changelist_filters": f"team__id__exact={t.pk}&status__exact=open",
        }),
    ]:
        response = client.get(path, params)
        assert response.status_code == 200
        assert f'id="site-name"><a href="{home}"' in response.content.decode()
