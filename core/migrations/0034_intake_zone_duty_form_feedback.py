import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0033_gcal_duty_roster_sync'),
    ]

    operations = [
        migrations.AlterField(
            model_name='intakepath',
            name='name',
            field=models.CharField(help_text="What the user sees in step 1 of the wizard («What's your question?»).", max_length=128, verbose_name='Name'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='duty_calendar',
            field=models.ForeignKey(blank=True, help_text='Used only when the duty role above has no schedule entry.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='zones', to='core.dutycalendar', verbose_name='Duty calendar (fallback, if no schedule)'),
        ),
    ]
