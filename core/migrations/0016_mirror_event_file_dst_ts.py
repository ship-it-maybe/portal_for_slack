from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0015_mirror_event_text_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="mirrorevent",
            name="file_dst_ts",
            field=models.JSONField(
                blank=True,
                default=list,
                verbose_name="ts сообщений internal с зеркальными файлами",
            ),
        ),
    ]
