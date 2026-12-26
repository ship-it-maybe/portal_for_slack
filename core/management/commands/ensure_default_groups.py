"""Create the built-in permission groups."""

from __future__ import annotations

from typing import Any

from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand
from django.db.models import Q

_OPERATIONAL_MODELS: tuple[str, ...] = (
    "team",
    "zone",
    "intakepath",
    "intaketemplate",
    "dutymember",
    "dutyrosterentry",
    "dutycalendar",
    "teamadmin",
    "request",
    "intakeoutcomelog",
)

_LEAD_ACTIONS: tuple[str, ...] = ("add", "change", "view")
_OBSERVER_ACTIONS: tuple[str, ...] = ("view",)

# Removing a shift and removing a person require different permissions.
_LEAD_EXTRA_CODENAMES: tuple[str, ...] = ("delete_dutyrosterentry",)


def _operational_permissions(actions: tuple[str, ...]) -> list[Permission]:
    codenames = [f"{action}_{model}" for model in _OPERATIONAL_MODELS for action in actions]
    return list(
        Permission.objects.filter(
            Q(content_type__app_label="core") & Q(codename__in=codenames)
        )
    )


def _extra_permissions(codenames: tuple[str, ...]) -> list[Permission]:
    return list(
        Permission.objects.filter(
            Q(content_type__app_label="core") & Q(codename__in=codenames)
        )
    )


class Command(BaseCommand):
    help = "Create/update the default groups «Team lead» and «Observer» (idempotent)."

    def handle(self, *args: Any, **options: Any) -> None:
        lead, lead_created = Group.objects.get_or_create(name="Team lead")
        lead_perms = _operational_permissions(_LEAD_ACTIONS) + _extra_permissions(
            _LEAD_EXTRA_CODENAMES
        )
        lead.permissions.add(*lead_perms)
        # Log text stays English (pod logs); the group's own `name` is admin
        # data (shown in Django Admin's group list) and is intentionally left
        # untouched — it's a lookup key used elsewhere (see
        # tests/test_dashboard_permissions.py), not a log string.
        self.stdout.write(
            f"ensure_default_groups: team-lead group "
            f"({'created' if lead_created else 'exists'}, {len(lead_perms)} perms ensured)"
        )

        observer, observer_created = Group.objects.get_or_create(name="Observer")
        observer_perms = _operational_permissions(_OBSERVER_ACTIONS)
        observer.permissions.add(*observer_perms)
        self.stdout.write(
            f"ensure_default_groups: observer group "
            f"({'created' if observer_created else 'exists'}, "
            f"{len(observer_perms)} perms ensured)"
        )
