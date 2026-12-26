from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0014_mirror_event_files_tracking"),
    ]

    operations = [
        migrations.AddField(
            model_name="mirrorevent",
            name="text_status",
            field=models.CharField(
                blank=True,
                choices=[
                    ("pending", "Ожидает / в ретраях"),
                    ("ok", "Текст доставлен"),
                    ("failed", "Ретраи исчерпаны"),
                ],
                default="",
                max_length=16,
                verbose_name="Статус текста",
            ),
        ),
        migrations.AddField(
            model_name="mirrorevent",
            name="text_error",
            field=models.TextField(blank=True, default="", verbose_name="Ошибка текста"),
        ),
        migrations.AddField(
            model_name="mirrorevent",
            name="text_attempts",
            field=models.PositiveSmallIntegerField(
                default=0, verbose_name="Попытки доставки текста"
            ),
        ),
        migrations.AlterField(
            model_name="mirrorevent",
            name="files_status",
            field=models.CharField(
                blank=True,
                choices=[
                    ("pending", "Ожидает / в ретраях"),
                    ("ok", "Вложения скопированы"),
                    ("failed", "Ретраи исчерпаны"),
                    ("skipped", "Вложений нет"),
                ],
                default="",
                max_length=16,
                verbose_name="Статус вложений",
            ),
        ),
    ]
