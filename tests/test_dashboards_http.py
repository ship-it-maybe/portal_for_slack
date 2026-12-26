"""HTTP checks for the dashboards via Django's test client.

Checks page availability (200), presence of the Russian labels, inline-SVG
rendering, and row-level scoping (a lead sees only their own team's data).
"""

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

from core.models import Request, RequestStatus, Team, TeamMembership, Zone

pytestmark = pytest.mark.django_db


def _team(trigger):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_{trigger}", created_by="t"
    )


_TS = [0]


def _request(team, **kw):
    _TS[0] += 1
    ts = f"{_TS[0]}.1"
    defaults = dict(
        team=team,
        source_channel_id="C1",
        source_root_ts=ts,
        source_invocation_ts=ts,
        author_user_id="U_AUTHOR",
        question_text="вопрос",
        status=RequestStatus.OPEN,
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def test_team_load_dashboard_200_and_russian_labels():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team("aa")
    _request(t)

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:analytics_team_load"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Нагрузка по командам" in body
    assert "В пределах SLA" in body
    assert "<svg" in body  # inline-SVG chart is rendered


def test_member_load_dashboard_200_and_russian_labels():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team("aa")
    _request(t, duty_user_id="U_DUTY", answered_by_user_id="U_RESP")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:analytics_member_load"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Нагрузка по участникам" in body
    assert "Дежурств" in body


def test_admin_index_links_to_dashboards():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert reverse("admin:analytics_team_load") in body
    assert "Аналитика" in body


def test_admin_index_has_one_access_destination_and_preserves_advanced_forms():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:index"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert body.count(reverse("admin:team_access")) == 1
    for name in ("auth_group", "auth_user", "core_teammembership", "core_teamadmin"):
        url = reverse(f"admin:{name}_changelist")
        assert url not in body
        assert c.get(url).status_code == 200


def test_admin_index_access_destination_hidden_for_non_superuser():
    lead = User.objects.create_user("lead8", password="x", is_staff=True)
    t = _team("gg")
    TeamMembership.objects.create(user=lead, team=t)
    c = Client()
    c.force_login(lead)
    resp = c.get(reverse("admin:index"))
    assert resp.status_code == 200
    assert reverse("admin:team_access") not in resp.content.decode("utf-8")


def test_dashboard_scoping_member_sees_only_own_team_data():
    u = User.objects.create_user("lead", password="x", is_staff=True)
    t1, t2 = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=u, team=t1)
    _request(t1, duty_user_id="U_OWN")
    _request(t2, duty_user_id="U_FOREIGN")

    c = Client()
    c.force_login(u)
    resp = c.get(reverse("admin:analytics_member_load"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "U_OWN" in body
    assert "U_FOREIGN" not in body


def test_dashboard_team_filter_via_get():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t1, t2 = _team("aa"), _team("bb")
    _request(t1, duty_user_id="U_AA")
    _request(t2, duty_user_id="U_BB")

    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:analytics_member_load"), {"team": t1.id})
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "U_AA" in body
    assert "U_BB" not in body


def test_team_load_zone_filter_via_get():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team("aa")
    z1 = Zone.objects.create(team=t, name="Логистика")
    z2 = Zone.objects.create(team=t, name="Финансы")
    _request(t, zone=z1, question_text="по логистике")
    _request(t, zone=z2, question_text="по финансам")

    c = Client()
    c.force_login(su)
    # The filter dropdown is present on the page.
    resp = c.get(reverse("admin:analytics_team_load"))
    body = resp.content.decode("utf-8")
    assert "Логистика" in body and "Финансы" in body

    # The applied filter narrows the zone breakdown to the selected one.
    resp = c.get(reverse("admin:analytics_team_load"), {"zone": z1.id})
    assert resp.status_code == 200
    rows = resp.content.decode("utf-8").split("Обращения по направлениям", 1)[1]
    assert "Логистика" in rows
    assert "Финансы" not in rows


def test_dashboard_requires_staff_login():
    # Anonymous → redirect to the admin login.
    c = Client()
    resp = c.get(reverse("admin:analytics_team_load"))
    assert resp.status_code in (301, 302)
    assert "/admin/login" in resp.url
