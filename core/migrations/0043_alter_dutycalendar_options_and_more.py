from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0042_zone_parent'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='dutycalendar',
            options={'ordering': ['team', 'id'], 'verbose_name': 'Duty calendar (fallback)', 'verbose_name_plural': 'Duty calendars (fallback)'},
        ),
        migrations.RemoveField(
            model_name='dutycalendar',
            name='sort_order',
        ),
    ]
