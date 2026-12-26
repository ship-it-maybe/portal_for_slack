"""Departments are edited INSIDE the schema page ("Request scheme"), as
children of a domain — "+ add department" creates a child `Zone`, the tree
preview shows the "domain → departments" level, the MIRROR-only guard is
visible in the UI.

Evidence: core/dashboards.py (`ZoneDepartmentCreateForm`,
`intake_tree_add_department_view`, `_zone_row(children=...)`,
`intake_tree_view`), core/admin.py (URL routing),
core/templates/admin/analytics/intake_tree.html.
"""

from __future__ import annotations

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

from core.models import IntakePath, Team, Zone, ZoneOutcomeType

pytestmark = pytest.mark.django_db


def _team(trigger="qa", **kw):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t", **kw
    )


def _path(team, name="Работа с обращениями", **kw):
    return IntakePath.objects.create(team=team, name=name, **kw)


def _zone(team, path=None, name="Домен", **kw):
    return Zone.objects.create(team=team, name=name, intake_path=path, **kw)


def _admin_client():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    return c


def test_add_department_to_mirror_domain_creates_child_zone():
    team = _team()
    path = _path(team, outcome_type="")
    domain = _zone(
        team, path, name="Работа с обращениями",
        outcome_type=ZoneOutcomeType.MIRROR, target_channel_id="C1",
    )
    c = _admin_client()

    resp = c.post(
        reverse("admin:intake_tree_add_department", args=[domain.pk]),
        {"name": "Почта", "duty_role": "mail_lead"},
    )

    assert resp.status_code == 302
    dept = Zone.objects.get(team=team, name="Почта")
    assert dept.parent_id == domain.id
    assert dept.duty_role == "mail_lead"
    assert dept.intake_path_id == path.id
    assert f"zone-{domain.pk}" in resp["Location"]


def test_add_department_to_non_mirror_domain_is_rejected():
    """MIRROR-only guard — the form doesn't bypass `Zone.clean()`."""
    team = _team()
    path = _path(team, outcome_type="")
    domain = _zone(
        team, path, name="Метрики",
        outcome_type=ZoneOutcomeType.STUB_LINK, target_channel_id="C1",
    )
    c = _admin_client()

    resp = c.post(
        reverse("admin:intake_tree_add_department", args=[domain.pk]),
        {"name": "Почта", "duty_role": "mail_lead"},
    )

    assert resp.status_code == 302
    assert not Zone.objects.filter(team=team, name="Почта").exists()


def test_add_department_without_duty_role_is_rejected():
    team = _team()
    path = _path(team, outcome_type="")
    domain = _zone(
        team, path, name="Домен", outcome_type=ZoneOutcomeType.MIRROR, target_channel_id="C1",
    )
    c = _admin_client()

    resp = c.post(
        reverse("admin:intake_tree_add_department", args=[domain.pk]),
        {"name": "Почта", "duty_role": ""},
    )

    assert resp.status_code == 302
    assert not Zone.objects.filter(team=team, name="Почта").exists()


def test_intake_tree_preview_includes_departments_under_domain():
    team = _team()
    path = _path(team, outcome_type="")
    domain = _zone(
        team, path, name="Работа с обращениями",
        outcome_type=ZoneOutcomeType.MIRROR, target_channel_id="C1",
    )
    Zone.objects.create(
        team=team, name="Почта", intake_path=path, parent=domain, duty_role="mail_lead",
    )
    c = _admin_client()

    resp = c.get(reverse("admin:intake_tree") + f"?team={team.id}")

    assert resp.status_code == 200
    text = resp.content.decode()
    assert "Почта" in text


def test_intake_tree_preview_departments_not_shown_as_top_level_domains():
    """A department (`Zone.parent` set) must not show up in the path's main
    domain list as a separate entity — only nested under its own domain.
    """
    team = _team()
    path = _path(team, outcome_type="")
    domain = _zone(
        team, path, name="Работа с обращениями",
        outcome_type=ZoneOutcomeType.MIRROR, target_channel_id="C1",
    )
    Zone.objects.create(
        team=team, name="Соцсети", intake_path=path, parent=domain, duty_role="social_lead",
    )
    c = _admin_client()

    resp = c.get(reverse("admin:intake_tree") + f"?team={team.id}")
    text = resp.content.decode()

    # The department name occurs exactly once — in the domain's departments
    # block, not as a separate top-level `it-zone` row.
    assert text.count("Соцсети") == 1


def test_intake_tree_view_children_attached_regardless_of_iteration_order():
    """Regression guard: domain and department are sorted by (sort_order,
    name) — if the department sorts BEFORE the domain in that order, it must
    still end up under the domain, not get lost (intake_tree_view does two
    passes, not one)."""
    team = _team()
    path = _path(team, outcome_type="")
    domain = _zone(
        team, path, name="Ю-домен", sort_order=1,
        outcome_type=ZoneOutcomeType.MIRROR, target_channel_id="C1",
    )
    Zone.objects.create(
        team=team, name="А-отдел", intake_path=path, parent=domain,
        duty_role="a_lead", sort_order=0,
    )
    c = _admin_client()

    resp = c.get(reverse("admin:intake_tree") + f"?team={team.id}")
    text = resp.content.decode()

    assert "А-отдел" in text
