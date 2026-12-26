from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0056_oidc_identity'),
    ]

    operations = [
        migrations.AlterField(
            model_name='team',
            name='duty_tz',
            field=models.CharField(default='UTC', help_text='For example, «Europe/Berlin». Used to compute the current duty officer from the calendar.', max_length=64, verbose_name='Time zone'),
        ),
    ]
