import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0021_alter_botsettings_gcal_timeout_sec_and_more'),
    ]

    operations = [
        migrations.AlterField(
            model_name='botsettings',
            name='auto_close_clarify_hours',
            field=models.PositiveIntegerField(default=24, help_text='Для запросов, где команда отправила «Уточнить у автора» и ждёт ответа.', verbose_name='Автозакрытие после уточнения, ч'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_alerts_enabled',
            field=models.BooleanField(default=False, help_text='Алерты о сбоях бота (Celery, зеркало) — раз в час.', verbose_name='Уведомления о сбоях включены'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='slack_department_field_id',
            field=models.CharField(blank=True, default='', help_text='Необязательно. ID поля профиля, откуда берём отдел автора. В Slack: админка организации → Profile field manager → нужное поле → ID вида «Xf0123ABCDEF». Только глобально.', max_length=64, verbose_name='Поле «отдел» в Slack'),
        ),
        migrations.AlterField(
            model_name='dutycalendar',
            name='is_default',
            field=models.BooleanField(default=False, help_text='Берётся, когда ни одно правило не сработало.', verbose_name='Календарь по умолчанию'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='field_type',
            field=models.CharField(choices=[('select', 'Выпадающий список')], default='select', help_text='Пока доступен только выпадающий список.', max_length=16, verbose_name='Тип поля'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='key',
            field=models.SlugField(help_text='Латиницей, без пробелов. По нему считается аналитика. Не меняется после первых ответов — иначе разойдётся история отчётов. Пусто — создастся из названия.', max_length=40, verbose_name='Тег для отчётов'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='label',
            field=models.CharField(max_length=150, verbose_name='Название для сотрудника'),
        ),
        migrations.AlterField(
            model_name='formfieldoption',
            name='value',
            field=models.SlugField(help_text='Латиницей, без пробелов; не меняется после первых ответов. Пусто — создастся из названия.', max_length=40, verbose_name='Тег варианта'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='target_calendar',
            field=models.ForeignKey(blank=True, help_text='Только для действия «Направить к календарю дежурств».', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='rules', to='core.dutycalendar', verbose_name='Какой календарь использовать'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='target_field',
            field=models.ForeignKey(blank=True, help_text='Только для действия «Раскрыть поле анкеты».', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='rules_as_target', to='core.formfield', verbose_name='Какое поле раскрыть'),
        ),
        migrations.AlterField(
            model_name='request',
            name='answered_by_user_id',
            field=models.CharField(blank=True, default='', help_text='Кто фактически отправил ответ.', max_length=32, verbose_name='Кто ответил (Slack ID)'),
        ),
        migrations.AlterField(
            model_name='request',
            name='first_response_seconds',
            field=models.PositiveIntegerField(blank=True, help_text='Время реакции: от создания до первого ответа.', null=True, verbose_name='Время до первого ответа, с'),
        ),
        migrations.AlterField(
            model_name='request',
            name='last_activity_at',
            field=models.DateTimeField(blank=True, help_text='По ней считается автозакрытие по неактивности.', null=True, verbose_name='Последняя активность'),
        ),
        migrations.AlterField(
            model_name='request',
            name='last_clarify_at',
            field=models.DateTimeField(blank=True, help_text='Когда команда отправила «Уточнить у автора». После уточнения действует отдельный таймер автозакрытия.', null=True, verbose_name='Последнее уточнение'),
        ),
        migrations.AlterField(
            model_name='request',
            name='routed_calendar',
            field=models.ForeignKey(blank=True, help_text='Календарь, по которому нашли дежурного.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='requests', to='core.dutycalendar', verbose_name='Сработавший календарь дежурств'),
        ),
        migrations.AlterField(
            model_name='team',
            name='duty_tz',
            field=models.CharField(default='Europe/Moscow', help_text='Например, «Europe/Moscow». По нему считается текущий дежурный по календарю.', max_length=64, verbose_name='Часовой пояс'),
        ),
    ]
