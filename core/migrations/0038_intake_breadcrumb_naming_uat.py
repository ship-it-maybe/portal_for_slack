import core.models
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0037_duty_sheet_url'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='botsettings',
            options={'verbose_name': 'Global settings', 'verbose_name_plural': 'Global settings'},
        ),
        migrations.AlterModelOptions(
            name='mirrorevent',
            options={'verbose_name': 'Mirror', 'verbose_name_plural': 'Mirror'},
        ),
        migrations.AlterField(
            model_name='team',
            name='auto_close_clarify_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='Auto-close after clarification, h'),
        ),
        migrations.AlterField(
            model_name='team',
            name='auto_close_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='Auto-close after answer, h'),
        ),
        migrations.AlterField(
            model_name='team',
            name='rate_limit_per_user_per_min',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='Invocations limit/min'),
        ),
        migrations.AlterField(
            model_name='team',
            name='skip_weekends',
            field=models.BooleanField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='Skip weekends'),
        ),
        migrations.AlterField(
            model_name='team',
            name='sla_normal_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='SLA, normal request (h)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='sla_urgent_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='SLA, urgent request (h)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='trigger_prefix',
            field=models.CharField(blank=True, default='', help_text='Empty — the global value from «Global settings» is used.', max_length=8, validators=[core.models.validate_trigger_prefix], verbose_name='Trigger prefix'),
        ),
        migrations.AlterField(
            model_name='team',
            name='work_day_end',
            field=models.CharField(blank=True, default='', help_text='Empty — the global value from «Global settings» is used.', max_length=5, verbose_name='Work day end'),
        ),
        migrations.AlterField(
            model_name='team',
            name='work_day_start',
            field=models.CharField(blank=True, default='', help_text='Empty — the global value from «Global settings» is used.', max_length=5, verbose_name='Work day start'),
        ),
    ]
