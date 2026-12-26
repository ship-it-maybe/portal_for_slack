# Generated for the "department without intake_path" bug.
#
# For a department (Zone.parent set), intake_path must match the parent
# domain's (Zone.clean, core/models.py:499-508) — this is an invariant, not a
# free-standing field. Before the ZoneModelAdmin fix (ZoneAdminForm.clean now
# inherits it automatically, the field is hidden in the form), a
# department's intake_path was a plain editable FK, and could be cleared or
# left empty when created via a legacy path — the very next save of that
# department in the admin then failed with ValidationError "A department
# must belong to the same team and request type as its parent domain", and
# the drift on already-existing data was invisible to the owner. This
# migration fixes the bad records that had already accumulated.

import logging

from django.db import migrations

logger = logging.getLogger("core.migrations")


def backfill_department_intake_path(apps, schema_editor):
    """Set a department's intake_path from its parent's intake_path wherever
    they disagree.

    Idempotent: a re-run finds no more discrepancies and changes nothing.
    Only touches Zone rows with parent_id IS NOT NULL (departments) — domains
    (parent empty) are left alone.
    """
    Zone = apps.get_model("core", "Zone")
    departments = Zone.objects.filter(parent__isnull=False).select_related("parent")
    fixed = 0
    skipped: list[str] = []
    for department in departments:
        # A parent that itself has no intake_path is exactly the class of bad
        # data this migration exists for. Copying NULL from it isn't safe: a
        # department with a WORKING path would end up empty, i.e. the
        # backfill would widen the breakage instead of fixing it. Those
        # domains aren't fixed here — just reported by name in the log so
        # someone can fix them by hand.
        if department.parent.intake_path_id is None:
            skipped.append(f"{department.parent.name} → {department.name}")
            continue
        if department.intake_path_id != department.parent.intake_path_id:
            department.intake_path_id = department.parent.intake_path_id
            department.save(update_fields=["intake_path"])
            fixed += 1
    if fixed:
        logger.info(
            "backfill_department_intake_path: departments fixed: %d", fixed
        )
    if skipped:
        logger.warning(
            "backfill_department_intake_path: skipped departments whose domain "
            "has no intake_path (fix manually): %s",
            "; ".join(skipped),
        )


def noop_reverse(apps, schema_editor):
    # No reverse transfer: before the fix, a department's intake_path was
    # either empty or wrongly out of sync — there's no need to restore that
    # broken state on rollback (the schema itself isn't changed by this
    # migration).
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0049_mirrorevent_files_sending_at_and_more'),
    ]

    operations = [
        migrations.RunPython(backfill_department_intake_path, noop_reverse),
    ]
