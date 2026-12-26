from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0017_auto_close_clarify_and_last_clarify_at'),
    ]

    operations = [
        migrations.AlterField(
            model_name='mirrorevent',
            name='text_status',
            field=models.CharField(blank=True, choices=[('pending', 'Ожидает / в ретраях'), ('sending', 'Захвачен, идёт пост'), ('ok', 'Текст доставлен'), ('failed', 'Ретраи исчерпаны')], default='', max_length=16, verbose_name='Статус текста'),
        ),
    ]
