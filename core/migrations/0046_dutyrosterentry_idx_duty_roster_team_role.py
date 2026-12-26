from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0045_botsettings_downtime_mode'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='dutyrosterentry',
            index=models.Index(fields=['team', 'role'], name='idx_duty_roster_team_role'),
        ),
    ]
