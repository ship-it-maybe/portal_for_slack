from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0029_t5_remove_links_placeholder'),
    ]

    operations = [
        migrations.AlterField(
            model_name='intakepath',
            name='is_urgent_flow',
            field=models.BooleanField(default=False, help_text='For paths that end in the request form (the «Mirror» outcome): pre-checks the «Urgent» checkbox — the user can still uncheck it (e.g. «Report a problem»). No effect on instant outcomes.', verbose_name='Urgent flow'),
        ),
    ]
