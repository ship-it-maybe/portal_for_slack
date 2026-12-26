"""Department zones use a one-level parent hierarchy and inherit team and request type."""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError

from core.models import IntakePath, Team, Zone
from core.services.intake import outcome_problems

pytestmark = pytest.mark.django_db


def _team(trigger="qa", **kw):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t", **kw
    )


def _path(team, name="Сообщить о проблеме", **kw):
    return IntakePath.objects.create(team=team, name=name, **kw)


def _zone(team, path=None, name="Домен", **kw):
    return Zone.objects.create(team=team, name=name, intake_path=path, **kw)


def test_child_zone_sets_parent_and_is_department():
    team = _team()
    path = _path(team, outcome_type="")
    parent = _zone(
        team, path, name="Работа с обращениями", outcome_type="mirror", target_channel_id="C123"
    )
    child = _zone(team, path, name="Почта", parent=parent, outcome_type="", duty_role="mail_lead")
    assert child.is_department is True
    assert parent.is_department is False
    assert list(parent.children.all()) == [child]


def test_depth_limited_to_one_level():
    team = _team()
    path = _path(team, outcome_type="")
    parent = _zone(team, path, name="Домен", outcome_type="mirror", target_channel_id="C1")
    child = _zone(team, path, name="Отдел", parent=parent, outcome_type="", duty_role="r1")
    grandchild = Zone(
        team=team, name="Под-отдел", intake_path=path, parent=child, outcome_type="", duty_role="r2"
    )
    with pytest.raises(ValidationError):
        grandchild.full_clean()


def test_child_must_share_parent_team_and_path():
    team = _team("a")
    other = _team("b")
    path = _path(team, outcome_type="")
    parent = _zone(team, path, name="Домен", outcome_type="mirror", target_channel_id="C1")
    other_path = _path(other, outcome_type="")
    bad = Zone(
        team=other, name="Чужой отдел", intake_path=other_path, parent=parent,
        outcome_type="", duty_role="r1",
    )
    with pytest.raises(ValidationError):
        bad.full_clean()


def test_child_valid_with_only_duty_role():
    team = _team()
    path = _path(team, outcome_type="")
    parent = _zone(team, path, name="Домен", outcome_type="mirror", target_channel_id="C1")
    child = _zone(team, path, name="Почта", parent=parent, outcome_type="", duty_role="mail_lead")
    assert outcome_problems(child) == []  # Empty outcome_type inherits; it is not an error.


def test_child_requires_duty_role():
    team = _team()
    path = _path(team, outcome_type="")
    parent = _zone(team, path, name="Домен", outcome_type="mirror", target_channel_id="C1")
    child = _zone(team, path, name="Почта", parent=parent, outcome_type="", duty_role="")
    assert outcome_problems(child)  # No duty role means nobody can be notified.


def test_departments_only_on_mirror_parent():
    team = _team()
    path = _path(team, outcome_type="")
    parent = _zone(team, path, name="Домен", outcome_type="duty_ping", duty_role="d1")
    _zone(team, path, name="Почта", parent=parent, outcome_type="", duty_role="mail_lead")
    with pytest.raises(ValidationError):
        parent.full_clean()  # A domain has children but is not MIRROR.


def test_backfill_department_intake_path_migration_fixes_mismatch():
    """The department-path backfill repairs legacy missing or mismatched paths.

    It is idempotent and leaves domains and already-correct departments unchanged."""
    import importlib

    from django.apps import apps as real_apps

    team = _team()
    path = _path(team, name="Тип А")
    other_path = _path(team, name="Тип Б")
    parent = _zone(team, path, name="Домен", outcome_type="mirror", target_channel_id="C1")
    empty_dept = Zone.objects.create(
        team=team, name="Почта", parent=parent, intake_path=None,
        outcome_type="", duty_role="mail_lead",
    )
    mismatched_dept = Zone.objects.create(
        team=team, name="Курьеры", parent=parent, intake_path=other_path,
        outcome_type="", duty_role="courier_lead",
    )

    migration = importlib.import_module(
        "core.migrations.0050_backfill_department_intake_path"
    )
    migration.backfill_department_intake_path(real_apps, None)

    empty_dept.refresh_from_db()
    mismatched_dept.refresh_from_db()
    parent.refresh_from_db()
    assert empty_dept.intake_path_id == path.id
    assert mismatched_dept.intake_path_id == path.id
    assert parent.intake_path_id == path.id  # The domain is unchanged.

    # A repeated backfill is idempotent and changes nothing.
    migration.backfill_department_intake_path(real_apps, None)
    empty_dept.refresh_from_db()
    assert empty_dept.intake_path_id == path.id


def test_child_creation_blocked_when_parent_not_mirror():
    """Reject a new department whose parent is not a MIRROR domain.

    Validate this from the child side before the parent is saved again."""
    team = _team()
    path = _path(team, outcome_type="")
    parent = _zone(team, path, name="Домен", outcome_type="duty_ping", duty_role="d1")
    child = Zone(team=team, name="Почта", intake_path=path, parent=parent, duty_role="mail_lead")
    with pytest.raises(ValidationError) as exc_info:
        child.full_clean()
    assert "Создать заявку" in str(exc_info.value)


def test_domain_intake_path_change_cascades_to_departments():
    """Changing a domain request type cascades to every department so routing remains valid."""
    team = _team()
    old_path = _path(team, name="IT-запрос", outcome_type="")
    new_path = _path(team, name="HR-запрос", outcome_type="")
    domain = _zone(team, old_path, name="Домен")
    department = Zone.objects.create(
        team=team, name="Почта", intake_path=old_path, parent=domain, duty_role="mail"
    )

    domain.intake_path = new_path
    domain.save()

    department.refresh_from_db()
    assert department.intake_path_id == new_path.id
    # The department remains valid after the domain path changes.
    department.full_clean()


def test_backfill_skips_departments_whose_domain_has_no_intake_path():
    """Do not erase a valid department path when its legacy parent domain has no path."""
    import importlib

    from django.apps import apps as real_apps

    team = _team()
    path = _path(team, outcome_type="")
    broken_domain = _zone(team, path, name="Домен без пути")
    department = Zone.objects.create(
        team=team, name="Почта", intake_path=path, parent=broken_domain, duty_role="mail"
    )
    # Null the domain path outside validation to reproduce damaged legacy data.
    Zone.objects.filter(pk=broken_domain.pk).update(intake_path=None)

    migration = importlib.import_module(
        "core.migrations.0050_backfill_department_intake_path"
    )
    migration.backfill_department_intake_path(real_apps, None)

    department.refresh_from_db()
    assert department.intake_path_id == path.id, "Keep the existing department route during backfill."


def test_cascade_respects_update_fields():
    """Cascade only when intake_path is actually persisted.

    An in-memory path change saved with unrelated update_fields must not move children."""
    team = _team()
    old_path = _path(team, name="IT-запрос", outcome_type="")
    new_path = _path(team, name="HR-запрос", outcome_type="")
    domain = _zone(team, old_path, name="Домен")
    department = Zone.objects.create(
        team=team, name="Почта", intake_path=old_path, parent=domain, duty_role="mail"
    )

    # Change the path only in memory, then persist a different field.
    domain.intake_path = new_path
    domain.name = "Домен переименованный"
    domain.save(update_fields=["name"])

    domain.refresh_from_db()
    department.refresh_from_db()
    assert domain.intake_path_id == old_path.id, "The stored topic should stay put."
    assert department.intake_path_id == old_path.id, "A draft change should leave the department in place."


def test_inactive_domain_cannot_drag_active_departments_to_outcome_path():
    """An inactive domain cannot move active departments onto a direct-outcome path.

    Bulk child updates bypass clean(), so reject the invalid cascade before updating."""
    team = _team()
    plain_path = _path(team, name="IT-запрос", outcome_type="")
    outcome_path = _path(team, name="FAQ", outcome_type="text")
    domain = _zone(team, plain_path, name="Домен", is_active=False)
    Zone.objects.create(
        team=team,
        name="Почта",
        intake_path=plain_path,
        parent=domain,
        duty_role="mail",
        is_active=True,
    )

    domain.intake_path = outcome_path
    with pytest.raises(ValidationError) as exc_info:
        domain.full_clean()
    # Match the distinctive clause rather than a common outcome-related fragment
    # that appears in many catalog messages.
    # The inactive-domain condition must select this specific validation branch.
    assert "Уберите его, прежде чем использовать активные отделы" in str(exc_info.value)


def test_cascade_fires_when_update_fields_uses_attname():
    """Accept both intake_path and intake_path_id in update_fields.

    Django permits the relation attname, and the child cascade must run for either spelling."""
    team = _team()
    old_path = _path(team, name="IT-запрос", outcome_type="")
    new_path = _path(team, name="HR-запрос", outcome_type="")
    domain = _zone(team, old_path, name="Домен")
    department = Zone.objects.create(
        team=team, name="Почта", intake_path=old_path, parent=domain, duty_role="mail"
    )

    domain.intake_path = new_path
    domain.save(update_fields=["intake_path_id"])

    domain.refresh_from_db()
    department.refresh_from_db()
    assert domain.intake_path_id == new_path.id
    assert department.intake_path_id == new_path.id, "Move the department with its parent."
