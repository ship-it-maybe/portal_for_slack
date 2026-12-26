import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0027_duty_roster'),
    ]

    operations = [
        migrations.AddField(
            model_name='zone',
            name='duty_role',
            field=models.SlugField(blank=True, default='', help_text='Matches «Role» in the duty roster (default «default»). Required for the «Ping the duty officer» outcome.', max_length=32, verbose_name='Duty role'),
        ),
        migrations.AddField(
            model_name='zone',
            name='outcome_type',
            field=models.CharField(choices=[('mirror', 'Mirror to the team channel (current behavior)'), ('stub_link', 'Link stub (points to a channel)'), ('duty_ping', 'Ping the duty officer'), ('suggest', 'Suggested links')], default='mirror', help_text='What happens when a user picks this domain in the wizard.', max_length=16, verbose_name='Outcome'),
        ),
        migrations.AddField(
            model_name='zone',
            name='target_channel_id',
            field=models.CharField(blank=True, default='', help_text='Referenced as a channel link in the outcome text (e.g. «see #channel») — the bot does not post there. Used by the «Link stub» outcome.', max_length=32, verbose_name='Target channel (link stub)'),
        ),
        migrations.CreateModel(
            name='IntakePath',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=128, verbose_name='Name')),
                ('description', models.CharField(blank=True, default='', help_text="Short subtitle shown under the name in the wizard's first step.", max_length=255, verbose_name='Description')),
                ('sort_order', models.IntegerField(default=0, verbose_name='Sort order')),
                ('is_active', models.BooleanField(default=True, verbose_name='Active')),
                ('is_urgent_flow', models.BooleanField(default=False, help_text='Shortest possible wizard for this path: reach the outcome in the fewest steps, skip the extra-details form (e.g. «Report a problem»).', verbose_name='Urgent flow')),
                ('team', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='intake_paths', to='core.team', verbose_name='Team')),
            ],
            options={
                'verbose_name': 'Intake path',
                'verbose_name_plural': 'Intake paths',
                'ordering': ['team', 'sort_order', 'name'],
                'unique_together': {('team', 'name')},
            },
        ),
        migrations.AddField(
            model_name='zone',
            name='intake_path',
            field=models.ForeignKey(blank=True, help_text='Level-1 branch of the intake wizard this domain belongs to. Empty — legacy single-level team (no wizard branching).', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='zones', to='core.intakepath', verbose_name='Intake path'),
        ),
        migrations.CreateModel(
            name='IntakeTemplate',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.SlugField(help_text='Short technical identifier, e.g. «metrics-stub», «sos-ping».', max_length=64, verbose_name='Key')),
                ('text', models.TextField(help_text='Placeholders: {duty_mention}, {channel_link}, {user}, {links}. Only these four are recognized — anything else is rejected on save.', verbose_name='Text')),
                ('team', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='intake_templates', to='core.team', verbose_name='Team')),
            ],
            options={
                'verbose_name': 'Outcome template',
                'verbose_name_plural': 'Outcome templates',
                'ordering': ['team', 'key'],
                'unique_together': {('team', 'key')},
            },
        ),
        migrations.AddField(
            model_name='zone',
            name='template',
            field=models.ForeignKey(blank=True, help_text='Text template rendered for the outcome (placeholders inside).', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='zones', to='core.intaketemplate', verbose_name='Outcome template'),
        ),
        migrations.CreateModel(
            name='IntakeOutcomeLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('outcome_type', models.CharField(choices=[('mirror', 'Mirror to the team channel (current behavior)'), ('stub_link', 'Link stub (points to a channel)'), ('duty_ping', 'Ping the duty officer'), ('suggest', 'Suggested links')], max_length=16, verbose_name='Outcome')),
                ('slack_user_id', models.CharField(max_length=32, verbose_name='Author (Slack ID)')),
                ('source_channel_id', models.CharField(blank=True, default='', max_length=32, verbose_name='Source channel ID')),
                ('message_ts', models.CharField(blank=True, default='', help_text='ts of the message that triggered the wizard, if known.', max_length=32, verbose_name='Message ts')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='Created')),
                ('team', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='intake_outcome_logs', to='core.team', verbose_name='Team')),
                ('zone', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='outcome_logs', to='core.zone', verbose_name='Responsibility domain')),
                ('intake_path', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='outcome_logs', to='core.intakepath', verbose_name='Intake path')),
            ],
            options={
                'verbose_name': 'Intake outcome log entry',
                'verbose_name_plural': 'Intake outcome log',
                'ordering': ['-created_at'],
                'indexes': [models.Index(fields=['team', 'created_at'], name='core_intake_team_id_ad7533_idx')],
            },
        ),
    ]
