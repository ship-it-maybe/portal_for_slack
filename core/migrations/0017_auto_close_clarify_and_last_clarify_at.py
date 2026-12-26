from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0016_mirror_event_file_dst_ts"),
    ]

    operations = [
        migrations.AddField(
            model_name="botsettings",
            name="auto_close_clarify_hours",
            field=models.PositiveIntegerField(
                default=24,
                help_text=(
                    "Для open-запросов, где команда отправила «Уточнить у автора» "
                    "(ожидание ответа автора, запрос не «в работе»)."
                ),
                verbose_name="Автозакрытие после уточнения, ч",
            ),
        ),
        migrations.AddField(
            model_name="request",
            name="last_clarify_at",
            field=models.DateTimeField(
                blank=True,
                help_text=(
                    "Когда команда отправила «Уточнить у автору». "
                    "Для open-запросов после уточнения действует отдельный таймер автозакрытия."
                ),
                null=True,
                verbose_name="Последнее уточнение",
            ),
        ),
        migrations.AddField(
            model_name="team",
            name="auto_close_clarify_hours",
            field=models.PositiveIntegerField(
                blank=True,
                null=True,
                verbose_name="Автозакрытие после уточнения, ч (override)",
            ),
        ),
        migrations.AlterField(
            model_name="botsettings",
            name="auto_close_hours",
            field=models.PositiveIntegerField(
                default=48, verbose_name="Автозакрытие после ответа, ч"
            ),
        ),
        migrations.AlterField(
            model_name="team",
            name="auto_close_hours",
            field=models.PositiveIntegerField(
                blank=True,
                null=True,
                verbose_name="Автозакрытие после ответа, ч (override)",
            ),
        ),
    ]
