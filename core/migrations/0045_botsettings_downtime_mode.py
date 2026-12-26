from django.db import migrations, models

NEUTRAL_DOWNTIME_MESSAGE = (
    ":warning: We're experiencing technical issues. Please contact "
    "your support team directly until this is resolved."
)


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0044_remove_form_field_subsystem'),
    ]

    operations = [
        migrations.AddField(
            model_name='botsettings',
            name='downtime_message',
            field=models.TextField(default=NEUTRAL_DOWNTIME_MESSAGE, help_text='Sent as an ephemeral reply to the author instead of the usual flow while downtime mode is on.', verbose_name='Downtime message'),
        ),
        migrations.AddField(
            model_name='botsettings',
            name='downtime_mode',
            field=models.BooleanField(default=False, help_text='Kill switch. While enabled, EVERY command (!trigger / @bot) — for all teams — replies with the message below only: no wizard, no request, no mirror.', verbose_name='Downtime mode'),
        ),
    ]
