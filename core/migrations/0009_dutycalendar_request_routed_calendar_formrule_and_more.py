import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0008_formfield_formfieldoption_requestfieldanswer_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='DutyCalendar',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=150, verbose_name='Название')),
                ('calendar_id', models.CharField(help_text='Напр. c_abc123@group.calendar.google.com', max_length=255, verbose_name='Google Calendar ID')),
                ('is_default', models.BooleanField(default=False, help_text='Используется, когда ни одно правило маршрутизации не сработало.', verbose_name='Основной (фолбэк)')),
                ('is_active', models.BooleanField(default=True, verbose_name='Активен')),
                ('sort_order', models.IntegerField(default=0, verbose_name='Порядок')),
                ('team', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='duty_calendars', to='core.team', verbose_name='Команда')),
            ],
            options={
                'verbose_name': 'Календарь дежурств',
                'verbose_name_plural': 'Календари дежурств',
                'ordering': ['team', 'sort_order', 'id'],
            },
        ),
        migrations.AddField(
            model_name='request',
            name='routed_calendar',
            field=models.ForeignKey(blank=True, help_text='Какой календарь использовался для поиска дежурного (Этап 4).', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='requests', to='core.dutycalendar', verbose_name='Сработавший календарь дежурств'),
        ),
        migrations.CreateModel(
            name='FormRule',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(blank=True, default='', max_length=150, verbose_name='Название правила')),
                ('logic', models.CharField(choices=[('all', 'Все условия (И)'), ('any', 'Любое условие (ИЛИ)')], default='all', max_length=8, verbose_name='Объединение условий')),
                ('action', models.CharField(choices=[('show_field', 'Показать поле'), ('route_calendar', 'Направить к календарю')], max_length=20, verbose_name='Действие')),
                ('is_active', models.BooleanField(default=True, verbose_name='Активно')),
                ('sort_order', models.IntegerField(default=0, verbose_name='Порядок')),
                ('target_calendar', models.ForeignKey(blank=True, help_text='Для действия «Направить к календарю».', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='rules', to='core.dutycalendar', verbose_name='Направить к календарю')),
                ('target_field', models.ForeignKey(blank=True, help_text='Для действия «Показать поле».', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='rules_as_target', to='core.formfield', verbose_name='Показать поле')),
                ('team', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='form_rules', to='core.team', verbose_name='Команда')),
            ],
            options={
                'verbose_name': 'Правило анкеты',
                'verbose_name_plural': 'Правила анкеты',
                'ordering': ['team', 'sort_order', 'id'],
            },
        ),
        migrations.CreateModel(
            name='FormRuleCondition',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('sort_order', models.IntegerField(default=0, verbose_name='Порядок')),
                ('rule', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='conditions', to='core.formrule', verbose_name='Правило')),
                ('when_field', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='conditions_as_field', to='core.formfield', verbose_name='Поле')),
                ('when_option', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='conditions', to='core.formfieldoption', verbose_name='Вариант')),
            ],
            options={
                'verbose_name': 'Условие правила',
                'verbose_name_plural': 'Условия правила',
                'ordering': ['rule', 'sort_order', 'id'],
            },
        ),
        migrations.AddConstraint(
            model_name='dutycalendar',
            constraint=models.UniqueConstraint(condition=models.Q(('is_default', True)), fields=('team',), name='uniq_one_default_calendar_per_team'),
        ),
    ]
