from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0028_intake_branching'),
    ]

    operations = [
        migrations.AlterField(
            model_name='intaketemplate',
            name='text',
            field=models.TextField(help_text='Placeholders: {duty_mention}, {channel_link}, {user}. Only these three are recognized — anything else is rejected on save. Links to boards/docs go as plain text right in the template.', verbose_name='Text'),
        ),
    ]
