from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0012_rename_zone_verbose_names"),
    ]

    operations = [
        migrations.AddField(
            model_name="botsettings",
            name="ops_alert_channel_id",
            field=models.CharField(
                blank=True,
                default="",
                max_length=32,
                verbose_name="Ops-канал Slack (ID)",
                help_text="Куда слать health-алерты и еженедельную сводку (C…). "
                "Пусто = OPS_ALERT_CHANNEL_ID из env.",
            ),
        ),
        migrations.AddField(
            model_name="botsettings",
            name="ops_alerts_enabled",
            field=models.BooleanField(
                default=False,
                verbose_name="Ops-алерты включены",
            ),
        ),
        migrations.AddField(
            model_name="botsettings",
            name="ops_digest_enabled",
            field=models.BooleanField(
                default=False,
                verbose_name="Еженедельная ops-сводка включена",
            ),
        ),
    ]
