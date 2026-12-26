from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0050_backfill_department_intake_path'),
    ]

    operations = [
        migrations.AddField(
            model_name='request',
            name='single_channel',
            field=models.BooleanField(default=False, verbose_name='Single-channel mode'),
        ),
    ]
