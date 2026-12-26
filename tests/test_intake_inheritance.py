"""Departments: `resolve_outcome` for a child Zone (a "department")
inherits empty fields from the parent domain and prioritizes its own
`duty_role`.

Evidence: core/services/intake.py (resolve_outcome), core/models.py (Zone.parent).
"""

from __future__ import annotations

import pytest

from core.models import IntakePath, Team, Zone
from core.services.intake import resolve_outcome

pytestmark = pytest.mark.django_db


def _team(trigger="qa", **kw):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t", **kw
    )


def _path(team, name="Сообщить о проблеме", **kw):
    return IntakePath.objects.create(team=team, name=name, **kw)


def _zone(team, path=None, name="Домен", **kw):
    return Zone.objects.create(team=team, name=name, intake_path=path, **kw)


def test_child_inherits_outcome_overrides_duty_role():
    team = _team()
    path = _path(team, outcome_type="")
    parent = _zone(
        team, path, name="Домен",
        outcome_type="mirror", target_channel_id="C999", duty_role="parent_role",
    )
    child = _zone(team, path, name="Почта", parent=parent, outcome_type="", duty_role="mail_lead")
    out = resolve_outcome(child)
    assert out.outcome_type == "mirror"     # inherited
    assert out.target_channel_id == "C999"  # inherited
    assert out.duty_role == "mail_lead"     # overridden


def test_parent_zone_unaffected_by_inheritance_logic():
    team = _team()
    path = _path(team, outcome_type="")
    parent = _zone(
        team, path, name="Домен",
        outcome_type="mirror", target_channel_id="C999", duty_role="parent_role",
    )
    out = resolve_outcome(parent)
    assert out.outcome_type == "mirror"
    assert out.target_channel_id == "C999"
    assert out.duty_role == "parent_role"


def test_intake_path_without_parent_attribute_unaffected():
    # IntakePath has no `parent` -> getattr(..., None) preserves old behavior.
    team = _team()
    path = _path(team, outcome_type="duty_ping", duty_role="p1")
    out = resolve_outcome(path)
    assert out.outcome_type == "duty_ping"
    assert out.duty_role == "p1"
