from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0018_alter_mirrorevent_text_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='request',
            name='duty_user_name',
            field=models.CharField(blank=True, default='', max_length=128, verbose_name='Дежурный при создании (имя)'),
        ),
    ]
