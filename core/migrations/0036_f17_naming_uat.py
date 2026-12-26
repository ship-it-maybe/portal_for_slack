from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0035_zone_duty_role_mirror_help'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='dutycalendar',
            options={'ordering': ['team', 'sort_order', 'id'], 'verbose_name': 'Duty calendar (fallback)', 'verbose_name_plural': 'Duty calendars (fallback)'},
        ),
        migrations.AlterModelOptions(
            name='dutymember',
            options={'ordering': ['team', 'display_name'], 'verbose_name': 'Duty officer', 'verbose_name_plural': 'Duty officers'},
        ),
        migrations.AlterModelOptions(
            name='dutyrosterentry',
            options={'ordering': ['team', '-date', 'role'], 'verbose_name': 'Roster shift', 'verbose_name_plural': 'Duty roster'},
        ),
        migrations.AlterModelOptions(
            name='intakeoutcomelog',
            options={'ordering': ['-created_at'], 'verbose_name': 'Instant reply', 'verbose_name_plural': 'Instant replies'},
        ),
    ]
