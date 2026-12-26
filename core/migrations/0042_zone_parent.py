import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0041_intakepath_duty_calendar_intakepath_duty_role_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='zone',
            name='parent',
            field=models.ForeignKey(blank=True, help_text='If set, this is a department of the parent domain: it inherits the outcome and only overrides the duty role.', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='children', to='core.zone', verbose_name='Parent domain (this is a department)'),
        ),
    ]
