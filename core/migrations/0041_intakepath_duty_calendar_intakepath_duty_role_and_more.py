import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0040_zone_name_unique_per_path'),
    ]

    operations = [
        migrations.AddField(
            model_name='intakepath',
            name='duty_calendar',
            field=models.ForeignKey(blank=True, help_text='Used only when the duty role above has no schedule entry.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='intake_paths', to='core.dutycalendar', verbose_name='Duty calendar (fallback, if no schedule)'),
        ),
        migrations.AddField(
            model_name='intakepath',
            name='duty_role',
            field=models.SlugField(blank=True, default='', help_text="Picks the request's duty officer by «Role» in the duty roster (default «default»; schedule first, calendar as fallback). Required for «Ping the duty officer».", max_length=32, verbose_name='Duty role'),
        ),
        migrations.AddField(
            model_name='intakepath',
            name='outcome_type',
            field=models.CharField(blank=True, choices=[('mirror', 'Create a request in the team channel'), ('stub_link', 'Link stub (points to a channel)'), ('duty_ping', 'Ping the duty officer'), ('suggest', 'Suggested links')], default='', help_text='Optional: if set, picking this request type ends right here instead of opening a second step with domains.', max_length=16, verbose_name='Direct outcome'),
        ),
        migrations.AddField(
            model_name='intakepath',
            name='target_channel_id',
            field=models.CharField(blank=True, default='', help_text='Referenced as a channel link in the outcome text (e.g. «see #channel») — the bot does not post there. Used by the «Link stub» outcome.', max_length=32, verbose_name='Target channel (link stub)'),
        ),
        migrations.AddField(
            model_name='intakepath',
            name='template',
            field=models.ForeignKey(blank=True, help_text='Text template rendered for the outcome (placeholders inside).', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='intake_paths', to='core.intaketemplate', verbose_name='Outcome template'),
        ),
        migrations.AddField(
            model_name='request',
            name='intake_path',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='requests', to='core.intakepath', verbose_name='Request type'),
        ),
    ]
