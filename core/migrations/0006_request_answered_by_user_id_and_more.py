from django.db import migrations, models
from django.db.models import F
from django.db.models.functions import Coalesce


def backfill_last_activity(apps, schema_editor):
    """Backfill existing rows: last_activity_at = answered_at, or created_at
    if there's no answer.

    The new analytics fields (answered_by_user_id, first_response_seconds)
    stay empty/null wherever the history is unknown.
    """
    Request = apps.get_model("core", "Request")
    Request.objects.filter(last_activity_at__isnull=True).update(
        last_activity_at=Coalesce(F("answered_at"), F("created_at"))
    )


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0005_seed_botsettings'),
    ]

    operations = [
        migrations.AddField(
            model_name='request',
            name='answered_by_user_id',
            field=models.CharField(blank=True, default='', help_text='Заполняется при отправке ответа: кто фактически ответил.', max_length=32, verbose_name='Кто ответил (Slack ID)'),
        ),
        migrations.AddField(
            model_name='request',
            name='first_response_seconds',
            field=models.PositiveIntegerField(blank=True, help_text='Денормализованное время реакции (answered_at − created_at).', null=True, verbose_name='Время до первого ответа, с'),
        ),
        migrations.AddField(
            model_name='request',
            name='last_activity_at',
            field=models.DateTimeField(blank=True, help_text='Обновляется при создании, зеркалировании и ответе. По нему считается авто-закрытие по неактивности.', null=True, verbose_name='Последняя активность'),
        ),
        migrations.RunPython(backfill_last_activity, migrations.RunPython.noop),
    ]
