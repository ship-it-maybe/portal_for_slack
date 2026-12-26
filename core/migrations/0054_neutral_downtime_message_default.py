import hashlib
import logging

from django.db import migrations, models

logger = logging.getLogger("core.migrations")

# Only replace the original template so customized notices survive upgrades.
_OLD_DEFAULT_SHA256 = "9018c5599fcc796696ad2a1fba25f087cadd1a7c06177ddc48f4e293e551aeef"
NEW_DEFAULT = (
    ":warning: We're experiencing technical issues. Please contact "
    "your support team directly until this is resolved."
)


def backfill_neutral_downtime_message(apps, schema_editor):
    """Replace downtime_message with the neutral default wherever it still
    equals the old template value (matched via SHA-256, not the literal —
    see the module comment). Idempotent: a re-run finds no more matches and
    changes nothing. A value that differs from the old default (the admin
    already customized it) is left alone."""
    BotSettings = apps.get_model("core", "BotSettings")
    updated = 0
    for bs in BotSettings.objects.all():
        digest = hashlib.sha256(bs.downtime_message.encode("utf-8")).hexdigest()
        if digest == _OLD_DEFAULT_SHA256:
            bs.downtime_message = NEW_DEFAULT
            bs.save(update_fields=["downtime_message"])
            updated += 1
    if updated:
        logger.info(
            "backfill_neutral_downtime_message: rows updated: %d", updated
        )


def noop_reverse(apps, schema_editor):
    # Reverting doesn't restore the old text — this migration's schema
    # rollback isn't tied to the field's content.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0053_bot_language'),
    ]

    operations = [
        migrations.AlterField(
            model_name='botsettings',
            name='downtime_message',
            field=models.TextField(default=NEW_DEFAULT, help_text='Sent as an ephemeral reply to the author instead of the usual flow while downtime mode is on. Max 3000 characters (Slack text limit).', verbose_name='Downtime message'),
        ),
        migrations.RunPython(backfill_neutral_downtime_message, noop_reverse),
    ]
