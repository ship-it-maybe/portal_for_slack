"""Regression: the "depth exactly 1" invariant is protected against reparenting.

`Zone.clean()` already checked the chain UPWARD (`self.parent.parent_id`) —
a new department under someone else's department was caught right away. But
a node that ALREADY had its own children (departments) could be reparented
under a different domain: reparenting only changes `self.parent_id`, not
`parent.parent_id`, so the old check didn't see it — the tree ended up at
depth 2 (this matters for config import, which also relies on this invariant).

Evidence: core/models.py (`Zone.clean`).
"""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError

from core.models import Team, Zone, ZoneOutcomeType

pytestmark = pytest.mark.django_db


def test_reparenting_domain_with_departments_is_rejected():
    team = Team.objects.create(trigger="d2", internal_channel_id="C_INT", created_by="t")
    b = Zone.objects.create(team=team, name="B", outcome_type=ZoneOutcomeType.MIRROR)
    a = Zone.objects.create(team=team, name="A", outcome_type=ZoneOutcomeType.MIRROR)
    Zone.objects.create(
        team=team, name="D", parent=a, duty_role="mail_lead",
        outcome_type=ZoneOutcomeType.MIRROR,
    )

    # A already has department D. Trying to make A a department of B must fail —
    # otherwise D would end up at depth 2.
    a.parent = b
    a.duty_role = "a_lead"  # a department needs its own role — satisfy outcome_problems
    with pytest.raises(ValidationError):
        a.full_clean()


def test_domain_without_departments_can_still_become_a_department():
    """Sanity: the invariant doesn't break the legitimate case — a domain
    WITHOUT its own departments can still be made someone's department
    (ordinary depth 1)."""
    team = Team.objects.create(trigger="d3", internal_channel_id="C_INT", created_by="t")
    b = Zone.objects.create(team=team, name="B", outcome_type=ZoneOutcomeType.MIRROR)
    a = Zone.objects.create(team=team, name="A", outcome_type=ZoneOutcomeType.MIRROR)

    a.parent = b
    a.duty_role = "a_lead"
    a.full_clean()  # must not raise ValidationError
