import core.models
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0019_request_duty_user_name'),
    ]

    operations = [
        migrations.AlterField(
            model_name='botsettings',
            name='gcal_timeout_sec',
            field=models.PositiveIntegerField(default=5, help_text='Только глобально — на уровне команды не переопределяется.', verbose_name='Таймаут Google Calendar, с'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_alert_channel_id',
            field=models.CharField(blank=True, default='', help_text='Куда слать технические health-алерты и еженедельную сводку по командам (ID канала вида «C…»). Пусто = переменная окружения OPS_ALERT_CHANNEL_ID.', max_length=32, verbose_name='Операционный канал Slack (ID)'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_alerts_enabled',
            field=models.BooleanField(default=False, help_text='Health-алерты о сбоях бота (Celery, зеркалирование) — раз в час.', verbose_name='Технические алерты включены'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_digest_enabled',
            field=models.BooleanField(default=False, help_text='Сводка по нагрузке и SLA всех команд — по понедельникам.', verbose_name='Еженедельная сводка включена'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='retention_days',
            field=models.PositiveIntegerField(default=90, help_text='Только глобально — на уровне команды не переопределяется.', verbose_name='Хранение PII, дней'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='slack_department_field_id',
            field=models.CharField(blank=True, default='', help_text='Необязательно. ID кастомного профильного поля Slack, из которого бот берёт отдел автора запроса. Взять в Slack: админка организации → Profile field manager → нужное поле → ID вида «Xf0123ABCDEF» в адресной строке/настройках поля. Только глобально — на уровне команды не переопределяется.', max_length=64, verbose_name='ID поля department в Slack'),
        ),
        migrations.AlterField(
            model_name='dutycalendar',
            name='is_default',
            field=models.BooleanField(default=False, help_text='Используется, когда ни одно правило маршрутизации не сработало.', verbose_name='Календарь по умолчанию'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='field_type',
            field=models.CharField(choices=[('select', 'Выпадающий список')], default='select', help_text='В текущей версии доступен только выпадающий список.', max_length=16, verbose_name='Тип поля'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='action',
            field=models.CharField(choices=[('show_field', 'Раскрыть поле анкеты'), ('route_calendar', 'Направить к календарю дежурств')], max_length=20, verbose_name='Действие'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='target_calendar',
            field=models.ForeignKey(blank=True, help_text='Заполняйте, только если «Действие» = «Направить к календарю дежурств».', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='rules', to='core.dutycalendar', verbose_name='Какой календарь использовать'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='target_field',
            field=models.ForeignKey(blank=True, help_text='Заполняйте, только если «Действие» = «Раскрыть поле анкеты».', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='rules_as_target', to='core.formfield', verbose_name='Какое поле раскрыть'),
        ),
        migrations.AlterField(
            model_name='team',
            name='auto_close_clarify_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Пусто = использовать глобальное значение из «Настройки бота».', null=True, verbose_name='Автозакрытие после уточнения, ч'),
        ),
        migrations.AlterField(
            model_name='team',
            name='auto_close_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Пусто = использовать глобальное значение из «Настройки бота».', null=True, verbose_name='Автозакрытие после ответа, ч'),
        ),
        migrations.AlterField(
            model_name='team',
            name='duty_tz',
            field=models.CharField(default='Europe/Moscow', help_text='Имя тайм-зоны из базы tzdata, напр. «Europe/Moscow», «Asia/Yekaterinburg», «America/New_York». Используется при расчёте текущего дежурного по календарю.', max_length=64, verbose_name='Часовой пояс дежурств'),
        ),
        migrations.AlterField(
            model_name='team',
            name='internal_channel_id',
            field=models.CharField(help_text='ID приватного канала команды, куда бот зеркалит запросы. Взять в Slack: откройте канал → «О канале» (About) → внизу окна ID вида «C0123ABCDEF».', max_length=32, unique=True, verbose_name='Internal Slack channel ID'),
        ),
        migrations.AlterField(
            model_name='team',
            name='rate_limit_per_user_per_min',
            field=models.PositiveIntegerField(blank=True, help_text='Пусто = использовать глобальное значение из «Настройки бота».', null=True, verbose_name='Лимит вызовов/мин'),
        ),
        migrations.AlterField(
            model_name='team',
            name='skip_weekends',
            field=models.BooleanField(blank=True, help_text='Пусто = использовать глобальное значение из «Настройки бота».', null=True, verbose_name='Пропускать выходные'),
        ),
        migrations.AlterField(
            model_name='team',
            name='sla_normal_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Пусто = использовать глобальное значение из «Настройки бота».', null=True, verbose_name='SLA обычный, ч'),
        ),
        migrations.AlterField(
            model_name='team',
            name='sla_urgent_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Пусто = использовать глобальное значение из «Настройки бота».', null=True, verbose_name='SLA срочный, ч'),
        ),
        migrations.AlterField(
            model_name='team',
            name='trigger',
            field=models.CharField(help_text='Слово вызова бота, без префикса «!». Сотрудник пишет в публичном канале «!триггер вопрос» (или упоминает бота: «@бот триггер вопрос») — бот заводит запрос и зеркалит его в приватный канал команды.', max_length=32, unique=True, verbose_name='Триггер (без !)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='trigger_prefix',
            field=models.CharField(blank=True, default='', help_text='Пусто = использовать глобальное значение из «Настройки бота».', max_length=8, validators=[core.models.validate_trigger_prefix], verbose_name='Префикс вызова'),
        ),
        migrations.AlterField(
            model_name='team',
            name='work_day_end',
            field=models.CharField(blank=True, default='', help_text='Пусто = использовать глобальное значение из «Настройки бота».', max_length=5, verbose_name='Конец раб. дня'),
        ),
        migrations.AlterField(
            model_name='team',
            name='work_day_start',
            field=models.CharField(blank=True, default='', help_text='Пусто = использовать глобальное значение из «Настройки бота».', max_length=5, verbose_name='Начало раб. дня'),
        ),
    ]
