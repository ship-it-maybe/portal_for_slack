from django.db import migrations, models


def backfill_blank_language(apps, schema_editor):
    """Rows still equal to 0053's backfill default ('ru') are switched to ''
    — only that way do they actually start inheriting BOT_LANGUAGE.
    Idempotent: a re-run finds no more matches."""
    BotSettings = apps.get_model("core", "BotSettings")
    BotSettings.objects.filter(language="ru").update(language="")


def noop_reverse(apps, schema_editor):
    # Reverting doesn't restore 'ru' — the '' -> env -> 'ru' default
    # degradation gives equivalent behavior either way.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0054_neutral_downtime_message_default'),
    ]

    operations = [
        migrations.AlterField(
            model_name='botsettings',
            name='language',
            field=models.CharField(blank=True, choices=[('ru', 'Русский'), ('en', 'English')], default='', help_text='Language of the bot messages in Slack. Empty — falls back to the BOT_LANGUAGE environment variable. The admin interface language is switched separately, by the selector in the header.', max_length=8, verbose_name='Bot language in Slack'),
        ),
        migrations.RunPython(backfill_blank_language, noop_reverse),
    ]
