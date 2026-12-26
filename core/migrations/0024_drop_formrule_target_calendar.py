# Routing refactor, step 2 of 2: drop FormRule.target_calendar and remove the
# route_calendar choice from action. Kept as a separate migration (not folded
# into 0023): the "DROP CONSTRAINT" DDL on core_formrule can't run in the same
# transaction as a preceding DELETE on rows of the same table (Postgres:
# "pending trigger events"). The data was already carried over and the
# ROUTE_CALENDAR rules already deleted in 0023.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0023_zone_duty_calendar_drop_route'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='formrule',
            name='target_calendar',
        ),
        migrations.AlterField(
            model_name='formrule',
            name='action',
            field=models.CharField(choices=[('show_field', 'Раскрыть поле анкеты')], max_length=20, verbose_name='Действие'),
        ),
    ]
