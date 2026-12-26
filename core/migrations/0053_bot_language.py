from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0052_request_closed_notice_sent_at'),
    ]

    operations = [
        migrations.AddField(
            model_name='botsettings',
            name='language',
            field=models.CharField(choices=[('ru', 'Русский'), ('en', 'English')], default='ru', help_text='Language of the bot messages in Slack. The admin interface language is switched separately, by the selector in the header.', max_length=8, verbose_name='Bot language in Slack'),
        ),
        migrations.AddField(
            model_name='team',
            name='language',
            field=models.CharField(blank=True, choices=[('ru', 'Русский'), ('en', 'English')], default='', help_text='Empty — the global value from «Global settings» is used.', max_length=8, verbose_name='Bot language in Slack'),
        ),
    ]
