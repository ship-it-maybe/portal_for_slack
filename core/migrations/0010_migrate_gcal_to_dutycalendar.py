"""Stage 4: migrate the legacy `Team.gcal_calendar_id` into `DutyCalendar` (default).

Safe step: for every team with a calendar configured, create a default
`DutyCalendar` (if it doesn't already have one). The `gcal_calendar_id`
column itself is NOT touched — dropping it is a separate (destructive)
migration, run after owner confirmation.
"""

from django.db import migrations


def forward(apps, schema_editor):
    Team = apps.get_model("core", "Team")
    DutyCalendar = apps.get_model("core", "DutyCalendar")
    for team in Team.objects.all():
        gid = (team.gcal_calendar_id or "").strip()
        if not gid:
            continue
        if DutyCalendar.objects.filter(team=team, is_default=True).exists():
            continue
        DutyCalendar.objects.create(
            team=team,
            name="Основной",
            calendar_id=gid,
            is_default=True,
            is_active=True,
            sort_order=0,
        )


def backward(apps, schema_editor):
    # Reverting isn't mandatory: the data keeps living in Team.gcal_calendar_id.
    # To keep a re-run of forward() from creating duplicates, only delete the
    # default calendars this migration created (matched by the same name
    # literal used in forward() above).
    DutyCalendar = apps.get_model("core", "DutyCalendar")
    DutyCalendar.objects.filter(name="Основной", is_default=True).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0009_dutycalendar_request_routed_calendar_formrule_and_more"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
