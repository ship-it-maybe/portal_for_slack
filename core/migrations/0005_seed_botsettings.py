"""Data migration: seed the BotSettings(pk=1) row from the current django.conf.settings.

Values come from settings (which reads from env), so on the first deploy the
global settings row is exactly what was in env — behavior doesn't change.
Per-team override fields stay empty/NULL, so teams inherit the global row.
"""

from django.conf import settings
from django.db import migrations


def seed_botsettings(apps, schema_editor):
    BotSettings = apps.get_model("core", "BotSettings")
    BotSettings.objects.update_or_create(
        pk=1,
        defaults={
            "trigger_prefix": getattr(settings, "TRIGGER_PREFIX", "!"),
            "sla_normal_hours": getattr(settings, "SLA_NORMAL_HOURS", 24),
            "sla_urgent_hours": getattr(settings, "SLA_URGENT_HOURS", 4),
            "work_day_start": getattr(settings, "WORK_DAY_START", "10:00"),
            "work_day_end": getattr(settings, "WORK_DAY_END", "19:00"),
            "skip_weekends": getattr(settings, "SKIP_WEEKENDS", True),
            "auto_close_hours": getattr(settings, "AUTO_CLOSE_HOURS", 48),
            "retention_days": getattr(settings, "RETENTION_DAYS", 90),
            "rate_limit_per_user_per_min": getattr(
                settings, "RATE_LIMIT_PER_USER_PER_MIN", 10
            ),
            "gcal_timeout_sec": getattr(settings, "GCAL_TIMEOUT_SEC", 5),
            "slack_department_field_id": getattr(
                settings, "SLACK_DEPARTMENT_FIELD_ID", ""
            ),
        },
    )


def unseed_botsettings(apps, schema_editor):
    BotSettings = apps.get_model("core", "BotSettings")
    BotSettings.objects.filter(pk=1).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0004_botsettings_team_auto_close_hours_and_more"),
    ]

    operations = [
        migrations.RunPython(seed_botsettings, unseed_botsettings),
    ]
