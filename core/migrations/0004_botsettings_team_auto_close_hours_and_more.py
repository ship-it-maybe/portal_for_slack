import core.models
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0003_auto_bigautofield_and_index_renames'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='BotSettings',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('trigger_prefix', models.CharField(default='!', max_length=8, validators=[core.models.validate_trigger_prefix], verbose_name='Префикс вызова')),
                ('sla_normal_hours', models.PositiveIntegerField(default=24, verbose_name='SLA обычный, ч')),
                ('sla_urgent_hours', models.PositiveIntegerField(default=4, verbose_name='SLA срочный, ч')),
                ('work_day_start', models.CharField(default='10:00', max_length=5, verbose_name='Начало рабочего дня')),
                ('work_day_end', models.CharField(default='19:00', max_length=5, verbose_name='Конец рабочего дня')),
                ('skip_weekends', models.BooleanField(default=True, verbose_name='Пропускать выходные')),
                ('auto_close_hours', models.PositiveIntegerField(default=48, verbose_name='Автозакрытие, ч')),
                ('retention_days', models.PositiveIntegerField(default=90, verbose_name='Хранение PII, дней (global-only)')),
                ('rate_limit_per_user_per_min', models.PositiveIntegerField(default=10, verbose_name='Лимит вызовов/мин')),
                ('gcal_timeout_sec', models.PositiveIntegerField(default=5, verbose_name='Таймаут Google Calendar, с (global-only)')),
                ('slack_department_field_id', models.CharField(blank=True, default='', max_length=64, verbose_name='ID поля department в Slack (global-only)')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='Обновлено')),
            ],
            options={
                'verbose_name': 'Настройки бота',
                'verbose_name_plural': 'Настройки бота',
            },
        ),
        migrations.AddField(
            model_name='team',
            name='auto_close_hours',
            field=models.PositiveIntegerField(blank=True, null=True, verbose_name='Автозакрытие, ч (override)'),
        ),
        migrations.AddField(
            model_name='team',
            name='rate_limit_per_user_per_min',
            field=models.PositiveIntegerField(blank=True, null=True, verbose_name='Лимит вызовов/мин (override)'),
        ),
        migrations.AddField(
            model_name='team',
            name='skip_weekends',
            field=models.BooleanField(blank=True, null=True, verbose_name='Пропускать выходные (override)'),
        ),
        migrations.AddField(
            model_name='team',
            name='sla_normal_hours',
            field=models.PositiveIntegerField(blank=True, null=True, verbose_name='SLA обычный, ч (override)'),
        ),
        migrations.AddField(
            model_name='team',
            name='sla_urgent_hours',
            field=models.PositiveIntegerField(blank=True, null=True, verbose_name='SLA срочный, ч (override)'),
        ),
        migrations.AddField(
            model_name='team',
            name='trigger_prefix',
            field=models.CharField(blank=True, default='', help_text='Пусто = глобальный префикс из «Настройки бота».', max_length=8, validators=[core.models.validate_trigger_prefix], verbose_name='Префикс вызова (override)'),
        ),
        migrations.AddField(
            model_name='team',
            name='work_day_end',
            field=models.CharField(blank=True, default='', max_length=5, verbose_name='Конец раб. дня (override)'),
        ),
        migrations.AddField(
            model_name='team',
            name='work_day_start',
            field=models.CharField(blank=True, default='', max_length=5, verbose_name='Начало раб. дня (override)'),
        ),
        migrations.CreateModel(
            name='TeamMembership',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('team', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='memberships', to='core.team', verbose_name='Команда')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='team_memberships', to=settings.AUTH_USER_MODEL, verbose_name='Пользователь')),
            ],
            options={
                'verbose_name': 'Участник команды (доступ в админке)',
                'verbose_name_plural': 'Участники команд (доступ в админке)',
                'unique_together': {('user', 'team')},
            },
        ),
    ]
