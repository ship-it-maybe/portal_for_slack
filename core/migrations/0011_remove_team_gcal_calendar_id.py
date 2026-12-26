from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0010_migrate_gcal_to_dutycalendar'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='team',
            name='gcal_calendar_id',
        ),
    ]
