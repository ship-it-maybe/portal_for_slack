from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0031_intake_uat_naming'),
    ]

    operations = [
        migrations.AlterField(
            model_name='dutyrosterentry',
            name='role',
            field=models.SlugField(default='default', help_text='For different duty branches (e.g. «sos» — emergencies, «day» — the day shift). «default» — the regular duty officer.', max_length=32, verbose_name='Role'),
        ),
        migrations.AlterField(
            model_name='intakeoutcomelog',
            name='outcome_type',
            field=models.CharField(choices=[('mirror', 'Create a request in the team channel'), ('stub_link', 'Link stub (points to a channel)'), ('duty_ping', 'Ping the duty officer'), ('suggest', 'Suggested links')], max_length=16, verbose_name='Outcome'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='name',
            field=models.CharField(help_text='Shown to the user in the Slack wizard exactly as typed — no internal notes.', max_length=128, verbose_name='Name'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='outcome_type',
            field=models.CharField(choices=[('mirror', 'Create a request in the team channel'), ('stub_link', 'Link stub (points to a channel)'), ('duty_ping', 'Ping the duty officer'), ('suggest', 'Suggested links')], default='mirror', help_text='What happens when a user picks this domain in the wizard.', max_length=16, verbose_name='Outcome'),
        ),
    ]
