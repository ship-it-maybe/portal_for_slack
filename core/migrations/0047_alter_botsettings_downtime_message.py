from django.db import migrations, models

NEUTRAL_DOWNTIME_MESSAGE = (
    ":warning: We're experiencing technical issues. Please contact "
    "your support team directly until this is resolved."
)


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0046_dutyrosterentry_idx_duty_roster_team_role'),
    ]

    operations = [
        migrations.AlterField(
            model_name='botsettings',
            name='downtime_message',
            field=models.TextField(default=NEUTRAL_DOWNTIME_MESSAGE, help_text='Sent as an ephemeral reply to the author instead of the usual flow while downtime mode is on. Max 3000 characters (Slack text limit).', verbose_name='Downtime message'),
        ),
    ]
