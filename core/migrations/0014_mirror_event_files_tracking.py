from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0013_botsettings_ops_notify"),
    ]

    operations = [
        migrations.AddField(
            model_name="mirrorevent",
            name="expected_file_ids",
            field=models.JSONField(
                blank=True,
                default=list,
                verbose_name="Ожидаемые file_id источника",
            ),
        ),
        migrations.AddField(
            model_name="mirrorevent",
            name="files_uploaded",
            field=models.JSONField(
                blank=True,
                default=list,
                verbose_name="Уже скопированные file_id источника",
            ),
        ),
        migrations.AddField(
            model_name="mirrorevent",
            name="files_status",
            field=models.CharField(
                blank=True,
                choices=[
                    ("pending", "Ожидает / в ретраях"),
                    ("ok", "Вложения скопированы"),
                    ("failed", "Ретраи исчерпаны"),
                ],
                default="",
                max_length=16,
                verbose_name="Статус вложений",
            ),
        ),
        migrations.AddField(
            model_name="mirrorevent",
            name="files_error",
            field=models.TextField(blank=True, default="", verbose_name="Ошибка вложений"),
        ),
        migrations.AddField(
            model_name="mirrorevent",
            name="files_attempts",
            field=models.PositiveSmallIntegerField(
                default=0, verbose_name="Попытки копирования вложений"
            ),
        ),
    ]
