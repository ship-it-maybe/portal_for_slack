from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="request",
            name="author_name",
            field=models.CharField(
                blank=True,
                default="",
                max_length=128,
                verbose_name="Автор (имя из Slack)",
            ),
        ),
        migrations.AddField(
            model_name="request",
            name="author_department",
            field=models.CharField(
                blank=True,
                default="",
                max_length=128,
                verbose_name="Автор (department)",
            ),
        ),
    ]
