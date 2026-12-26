from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0034_intake_zone_duty_form_feedback'),
    ]

    operations = [
        migrations.AlterField(
            model_name='zone',
            name='duty_role',
            field=models.SlugField(blank=True, default='', help_text="Picks the request's duty officer by «Role» in the duty roster (default «default»; schedule first, calendar as fallback). Required for «Ping the duty officer».", max_length=32, verbose_name='Duty role'),
        ),
    ]
