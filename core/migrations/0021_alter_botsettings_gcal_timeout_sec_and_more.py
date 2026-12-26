import core.models
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0020_ux_audit_labels_help_text'),
    ]

    operations = [
        migrations.AlterField(
            model_name='botsettings',
            name='gcal_timeout_sec',
            field=models.PositiveIntegerField(default=5, help_text='Только глобально.', verbose_name='Таймаут Google Calendar (с)'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_alert_channel_id',
            field=models.CharField(blank=True, default='', help_text='Куда шлём алёрты и еженедельную сводку (ID канала вида «C…»). Пусто = переменная окружения OPS_ALERT_CHANNEL_ID.', max_length=32, verbose_name='Канал для уведомлений команды'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_alerts_enabled',
            field=models.BooleanField(default=False, help_text='Health-алерты о сбоях бота (Celery, зеркалирование) — раз в час.', verbose_name='Уведомления о сбоях включены'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='retention_days',
            field=models.PositiveIntegerField(default=90, help_text='Только глобально, по командам не меняется.', verbose_name='Хранение данных (дней)'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='slack_department_field_id',
            field=models.CharField(blank=True, default='', help_text='Необязательно. ID поля профиля, из которого берём отдел автора. Взять в Slack: админка организации → Profile field manager → нужное поле → ID вида «Xf0123ABCDEF» в адресной строке/настройках поля. Только глобально.', max_length=64, verbose_name='Поле «отдел» в Slack'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='is_revealed_only',
            field=models.BooleanField(default=False, help_text='Поле скрыто, пока его не покажет правило. Не включайте, пока правило не создано.', verbose_name='Показывать только по правилу'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='logic',
            field=models.CharField(choices=[('all', 'Все (И)'), ('any', 'Любое (ИЛИ)')], default='all', max_length=8, verbose_name='Как объединять условия'),
        ),
        migrations.AlterField(
            model_name='team',
            name='auto_close_clarify_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Пусто — берётся глобальное значение из «Настроек бота».', null=True, verbose_name='Автозакрытие после уточнения, ч'),
        ),
        migrations.AlterField(
            model_name='team',
            name='auto_close_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Пусто — берётся глобальное значение из «Настроек бота».', null=True, verbose_name='Автозакрытие после ответа, ч'),
        ),
        migrations.AlterField(
            model_name='team',
            name='duty_tz',
            field=models.CharField(default='Europe/Moscow', help_text='Например, «Europe/Moscow». Имя тайм-зоны из базы tzdata — используется при расчёте текущего дежурного по календарю.', max_length=64, verbose_name='Часовой пояс'),
        ),
        migrations.AlterField(
            model_name='team',
            name='internal_channel_id',
            field=models.CharField(help_text='Приватный канал, куда бот зеркалит заявки. В Slack: канал → «Об этом канале» → скопируйте ID вида «C0123ABCDEF» внизу.', max_length=32, unique=True, verbose_name='Внутренний канал команды'),
        ),
        migrations.AlterField(
            model_name='team',
            name='rate_limit_per_user_per_min',
            field=models.PositiveIntegerField(blank=True, help_text='Пусто — берётся глобальное значение из «Настроек бота».', null=True, verbose_name='Лимит вызовов/мин'),
        ),
        migrations.AlterField(
            model_name='team',
            name='skip_weekends',
            field=models.BooleanField(blank=True, help_text='Пусто — берётся глобальное значение из «Настроек бота».', null=True, verbose_name='Пропускать выходные'),
        ),
        migrations.AlterField(
            model_name='team',
            name='sla_normal_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Пусто — берётся глобальное значение из «Настроек бота».', null=True, verbose_name='SLA, обычная заявка (ч)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='sla_urgent_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Пусто — берётся глобальное значение из «Настроек бота».', null=True, verbose_name='SLA, срочная заявка (ч)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='trigger',
            field=models.CharField(help_text='Слово, которое пишут после «!». Например: «it» → «!it сломался ноут» (или упоминает бота: «@бот триггер вопрос») — бот заводит запрос и зеркалит его в приватный канал команды.', max_length=32, unique=True, verbose_name='Слово-триггер'),
        ),
        migrations.AlterField(
            model_name='team',
            name='trigger_prefix',
            field=models.CharField(blank=True, default='', help_text='Пусто — берётся глобальное значение из «Настроек бота».', max_length=8, validators=[core.models.validate_trigger_prefix], verbose_name='Префикс вызова'),
        ),
        migrations.AlterField(
            model_name='team',
            name='work_day_end',
            field=models.CharField(blank=True, default='', help_text='Пусто — берётся глобальное значение из «Настроек бота».', max_length=5, verbose_name='Конец раб. дня'),
        ),
        migrations.AlterField(
            model_name='team',
            name='work_day_start',
            field=models.CharField(blank=True, default='', help_text='Пусто — берётся глобальное значение из «Настроек бота».', max_length=5, verbose_name='Начало раб. дня'),
        ),
    ]
