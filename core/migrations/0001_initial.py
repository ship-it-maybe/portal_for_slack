from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="ProcessedEvent",
            fields=[
                (
                    "event_key",
                    models.CharField(
                        max_length=191, primary_key=True, serialize=False,
                        verbose_name="Ключ события",
                    ),
                ),
                (
                    "processed_at",
                    models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="Обработано"),
                ),
            ],
            options={
                "verbose_name": "Обработанное событие",
                "verbose_name_plural": "Обработанные события",
            },
        ),
        migrations.CreateModel(
            name="Team",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False)),
                ("trigger", models.CharField(max_length=32, unique=True, verbose_name="Триггер (без !)")),
                ("internal_channel_id", models.CharField(max_length=32, unique=True, verbose_name="Internal Slack channel ID")),
                ("gcal_calendar_id", models.CharField(blank=True, default="", max_length=255, verbose_name="Google Calendar ID")),
                ("duty_tz", models.CharField(default="Europe/Moscow", max_length=64, verbose_name="Часовой пояс дежурств")),
                ("is_active", models.BooleanField(default=True, verbose_name="Активна")),
                ("created_by", models.CharField(max_length=32, verbose_name="Создатель (Slack ID)")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="Обновлено")),
            ],
            options={
                "verbose_name": "Команда",
                "verbose_name_plural": "Команды",
            },
        ),
        migrations.CreateModel(
            name="Zone",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False)),
                ("name", models.CharField(max_length=128, verbose_name="Название")),
                ("sort_order", models.IntegerField(default=0, verbose_name="Порядок")),
                ("is_active", models.BooleanField(default=True, verbose_name="Активна")),
                (
                    "team",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="zones",
                        to="core.team",
                        verbose_name="Команда",
                    ),
                ),
            ],
            options={
                "verbose_name": "Зона",
                "verbose_name_plural": "Зоны",
                "ordering": ["team", "sort_order", "name"],
                "unique_together": {("team", "name")},
            },
        ),
        migrations.CreateModel(
            name="TeamAdmin",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False)),
                ("slack_user_id", models.CharField(max_length=32, verbose_name="Slack ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Создано")),
                (
                    "team",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="admins",
                        to="core.team",
                        verbose_name="Команда",
                    ),
                ),
            ],
            options={
                "verbose_name": "Админ команды",
                "verbose_name_plural": "Админы команд",
                "unique_together": {("team", "slack_user_id")},
            },
        ),
        migrations.CreateModel(
            name="Request",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False)),
                ("source_channel_id", models.CharField(max_length=32, verbose_name="Source channel ID")),
                ("source_root_ts", models.CharField(max_length=32, verbose_name="Source root ts (корень треда)")),
                ("source_invocation_ts", models.CharField(max_length=32, verbose_name="Source invocation ts (сообщение с !триггером)")),
                ("internal_thread_ts", models.CharField(blank=True, default="", max_length=32, verbose_name="Internal thread ts")),
                (
                    "urgency",
                    models.CharField(
                        choices=[("normal", "Обычная"), ("urgent", "Срочная")],
                        default="normal",
                        max_length=16,
                        verbose_name="Срочность",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("open", "Открыт"),
                            ("answered", "Отвечено"),
                            ("closed", "Закрыт"),
                        ],
                        default="open",
                        max_length=16,
                        verbose_name="Статус",
                    ),
                ),
                ("author_user_id", models.CharField(max_length=32, verbose_name="Автор (Slack ID)")),
                ("duty_user_id", models.CharField(blank=True, default="", max_length=32, verbose_name="Дежурный при создании (Slack ID)")),
                ("question_text", models.TextField(verbose_name="Текст вопроса")),
                ("sla_deadline", models.DateTimeField(blank=True, null=True, verbose_name="SLA дедлайн")),
                ("sla_breach_notified_at", models.DateTimeField(blank=True, null=True, verbose_name="Уведомление о просрочке")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Создан")),
                ("answered_at", models.DateTimeField(blank=True, null=True, verbose_name="Отвечен")),
                ("closed_at", models.DateTimeField(blank=True, null=True, verbose_name="Закрыт")),
                (
                    "team",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="requests",
                        to="core.team",
                        verbose_name="Команда",
                    ),
                ),
                (
                    "zone",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="requests",
                        to="core.zone",
                        verbose_name="Зона",
                    ),
                ),
            ],
            options={
                "verbose_name": "Запрос",
                "verbose_name_plural": "Запросы",
            },
        ),
        migrations.AddConstraint(
            model_name="request",
            constraint=models.UniqueConstraint(
                condition=models.Q(status__in=["open", "answered"]),
                fields=("source_channel_id", "source_root_ts", "team"),
                name="uniq_active_request_per_thread_team",
            ),
        ),
        migrations.AddIndex(
            model_name="request",
            index=models.Index(fields=["team", "status"], name="core_reques_team_id_status_idx"),
        ),
        migrations.AddIndex(
            model_name="request",
            index=models.Index(fields=["status", "sla_deadline"], name="core_reques_status_sla_idx"),
        ),
        migrations.AddIndex(
            model_name="request",
            index=models.Index(fields=["internal_thread_ts"], name="core_reques_int_ts_idx"),
        ),
        migrations.AddIndex(
            model_name="request",
            index=models.Index(fields=["source_channel_id", "source_root_ts"], name="core_reques_src_idx"),
        ),
        migrations.CreateModel(
            name="MirrorEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False)),
                (
                    "direction",
                    models.CharField(
                        choices=[
                            ("source->internal", "Исходный → Internal"),
                            ("internal->source", "Internal → Исходный"),
                        ],
                        max_length=24,
                        verbose_name="Направление",
                    ),
                ),
                ("src_ts", models.CharField(max_length=32, verbose_name="Source ts")),
                ("dst_ts", models.CharField(max_length=32, verbose_name="Destination ts")),
                ("src_channel_id", models.CharField(blank=True, default="", max_length=32, verbose_name="Source channel ID")),
                ("dst_channel_id", models.CharField(blank=True, default="", max_length=32, verbose_name="Destination channel ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Создано")),
                (
                    "request",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="mirror_events",
                        to="core.request",
                        verbose_name="Запрос",
                    ),
                ),
            ],
            options={
                "verbose_name": "Зеркальное событие",
                "verbose_name_plural": "Зеркальные события",
                "unique_together": {("request", "direction", "src_ts")},
            },
        ),
    ]
