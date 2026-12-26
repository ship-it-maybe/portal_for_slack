from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0051_request_single_channel'),
    ]

    operations = [
        migrations.AddField(
            model_name='request',
            name='closed_notice_sent_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Closed-thread notice sent at'),
        ),
    ]
