from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0043_alter_dutycalendar_options_and_more'),
    ]

    operations = [
        migrations.DeleteModel(
            name='FormRuleCondition',
        ),
        migrations.DeleteModel(
            name='RequestFieldAnswer',
        ),
        migrations.DeleteModel(
            name='FormRule',
        ),
        migrations.DeleteModel(
            name='FormFieldOption',
        ),
        migrations.DeleteModel(
            name='FormField',
        ),
    ]
