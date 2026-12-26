import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0007_request_core_reques_team_id_c4042c_idx_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='FormField',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.SlugField(help_text='Латиницей, без пробелов. По нему считается аналитика. Не меняется после первых ответов — иначе разойдётся история отчётов. Если оставить пустым — будет создан автоматически из названия.', max_length=40, verbose_name='Технический тег (для отчётов)')),
                ('label', models.CharField(max_length=150, verbose_name='Название (что увидит сотрудник)')),
                ('help_text', models.CharField(blank=True, default='', max_length=300, verbose_name='Подсказка под полем')),
                ('field_type', models.CharField(choices=[('select', 'Выпадающий список')], default='select', max_length=16, verbose_name='Тип поля')),
                ('required', models.BooleanField(default=False, verbose_name='Обязательное')),
                ('is_active', models.BooleanField(default=True, verbose_name='Активно')),
                ('is_revealed_only', models.BooleanField(default=False, help_text='Этап 4 (ветвление): поле скрыто и появляется, только если его открыло правило. Пока правил нет — включать не нужно.', verbose_name='Показывать только по правилу')),
                ('sort_order', models.IntegerField(default=0, verbose_name='Порядок')),
                ('team', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='form_fields', to='core.team', verbose_name='Команда')),
            ],
            options={
                'verbose_name': 'Поле анкеты',
                'verbose_name_plural': 'Поля анкеты',
                'ordering': ['team', 'sort_order', 'id'],
            },
        ),
        migrations.CreateModel(
            name='FormFieldOption',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('value', models.SlugField(help_text='Латиницей, без пробелов; не меняется после первых ответов. Пусто — сгенерируется из названия.', max_length=40, verbose_name='Технический тег варианта')),
                ('label', models.CharField(max_length=150, verbose_name='Название варианта')),
                ('sort_order', models.IntegerField(default=0, verbose_name='Порядок')),
                ('is_active', models.BooleanField(default=True, verbose_name='Активен')),
                ('field', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='options', to='core.formfield', verbose_name='Поле')),
            ],
            options={
                'verbose_name': 'Вариант поля',
                'verbose_name_plural': 'Варианты поля',
                'ordering': ['field', 'sort_order', 'id'],
            },
        ),
        migrations.CreateModel(
            name='RequestFieldAnswer',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('field_key', models.SlugField(max_length=40, verbose_name='Тег поля (снимок)')),
                ('field_label', models.CharField(max_length=150, verbose_name='Название поля (снимок)')),
                ('value_key', models.SlugField(blank=True, default='', max_length=40, verbose_name='Тег варианта (снимок)')),
                ('value_label', models.CharField(blank=True, default='', max_length=150, verbose_name='Название варианта (снимок)')),
                ('field', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='core.formfield', verbose_name='Поле (ссылка)')),
                ('option', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='core.formfieldoption', verbose_name='Вариант (ссылка)')),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='field_answers', to='core.request', verbose_name='Запрос')),
            ],
            options={
                'verbose_name': 'Ответ анкеты',
                'verbose_name_plural': 'Ответы анкеты',
                'ordering': ['request', 'id'],
            },
        ),
        migrations.AddConstraint(
            model_name='formfield',
            constraint=models.UniqueConstraint(fields=('team', 'key'), name='uniq_formfield_team_key'),
        ),
        migrations.AddConstraint(
            model_name='formfieldoption',
            constraint=models.UniqueConstraint(fields=('field', 'value'), name='uniq_option_field_value'),
        ),
        migrations.AddIndex(
            model_name='requestfieldanswer',
            index=models.Index(fields=['field_key', 'value_key'], name='core_reques_field_k_e6da49_idx'),
        ),
        migrations.AddConstraint(
            model_name='requestfieldanswer',
            constraint=models.UniqueConstraint(fields=('request', 'field_key'), name='uniq_answer_request_fieldkey'),
        ),
    ]
