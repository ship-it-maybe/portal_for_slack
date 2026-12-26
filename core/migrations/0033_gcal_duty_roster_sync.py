from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0032_alter_dutyrosterentry_role_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='dutyrosterentry',
            name='source',
            field=models.CharField(choices=[('manual', 'Manual'), ('gcal', 'Google Calendar sync')], default='manual', help_text="«Manual» rows are never touched by the Google Calendar sync. «Google Calendar sync» rows are created/updated/deleted automatically from the team's calendars.", max_length=16, verbose_name='Source'),
        ),
    ]
