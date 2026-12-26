from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0047_alter_botsettings_downtime_message'),
    ]

    operations = [
        migrations.AlterField(
            model_name='mirrorevent',
            name='files_status',
            field=models.CharField(blank=True, choices=[('pending', 'Pending / retrying'), ('sending', 'Claimed, uploading'), ('ok', 'Attachments copied'), ('failed', 'Retries exhausted'), ('skipped', 'No attachments')], default='', max_length=16, verbose_name='Attachments status'),
        ),
    ]
