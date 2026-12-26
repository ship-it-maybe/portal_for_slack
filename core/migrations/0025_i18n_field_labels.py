import core.models
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0024_drop_formrule_target_calendar'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='botsettings',
            options={'verbose_name': 'Bot settings', 'verbose_name_plural': 'Bot settings'},
        ),
        migrations.AlterModelOptions(
            name='dutycalendar',
            options={'ordering': ['team', 'sort_order', 'id'], 'verbose_name': 'Duty calendar', 'verbose_name_plural': 'Duty calendars'},
        ),
        migrations.AlterModelOptions(
            name='formfield',
            options={'ordering': ['team', 'sort_order', 'id'], 'verbose_name': 'Form field', 'verbose_name_plural': 'Form fields'},
        ),
        migrations.AlterModelOptions(
            name='formfieldoption',
            options={'ordering': ['field', 'sort_order', 'id'], 'verbose_name': 'Field option', 'verbose_name_plural': 'Field options'},
        ),
        migrations.AlterModelOptions(
            name='formrule',
            options={'ordering': ['team', 'sort_order', 'id'], 'verbose_name': 'Form rule', 'verbose_name_plural': 'Form rules'},
        ),
        migrations.AlterModelOptions(
            name='formrulecondition',
            options={'ordering': ['rule', 'sort_order', 'id'], 'verbose_name': 'Rule condition', 'verbose_name_plural': 'Rule conditions'},
        ),
        migrations.AlterModelOptions(
            name='mirrorevent',
            options={'verbose_name': 'Mirror event', 'verbose_name_plural': 'Mirror events'},
        ),
        migrations.AlterModelOptions(
            name='processedevent',
            options={'verbose_name': 'Processed event', 'verbose_name_plural': 'Processed events'},
        ),
        migrations.AlterModelOptions(
            name='request',
            options={'verbose_name': 'Request', 'verbose_name_plural': 'Requests'},
        ),
        migrations.AlterModelOptions(
            name='requestfieldanswer',
            options={'ordering': ['request', 'id'], 'verbose_name': 'Form answer', 'verbose_name_plural': 'Form answers'},
        ),
        migrations.AlterModelOptions(
            name='team',
            options={'verbose_name': 'Team', 'verbose_name_plural': 'Teams'},
        ),
        migrations.AlterModelOptions(
            name='teamadmin',
            options={'verbose_name': 'Team admin', 'verbose_name_plural': 'Team admins'},
        ),
        migrations.AlterModelOptions(
            name='teammembership',
            options={'verbose_name': 'Team member (admin access)', 'verbose_name_plural': 'Team members (admin access)'},
        ),
        migrations.AlterModelOptions(
            name='zone',
            options={'ordering': ['team', 'sort_order', 'name'], 'verbose_name': 'Responsibility domain', 'verbose_name_plural': 'Responsibility domains'},
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='auto_close_clarify_hours',
            field=models.PositiveIntegerField(default=24, help_text='For requests where the team sent «Ask the author to clarify» and is waiting for a reply.', verbose_name='Auto-close after clarification, h'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='auto_close_hours',
            field=models.PositiveIntegerField(default=48, verbose_name='Auto-close after answer, h'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='gcal_timeout_sec',
            field=models.PositiveIntegerField(default=5, help_text='Global only.', verbose_name='Google Calendar timeout (s)'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_alert_channel_id',
            field=models.CharField(blank=True, default='', help_text='Where alerts and the weekly digest are sent (channel ID like «C…»). Empty = OPS_ALERT_CHANNEL_ID environment variable.', max_length=32, verbose_name='Team notifications channel'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_alerts_enabled',
            field=models.BooleanField(default=False, help_text='Bot failure alerts (Celery, mirror) — once an hour.', verbose_name='Failure notifications enabled'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_digest_enabled',
            field=models.BooleanField(default=False, help_text='Load and SLA digest for all teams — on Mondays.', verbose_name='Weekly digest enabled'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='rate_limit_per_user_per_min',
            field=models.PositiveIntegerField(default=10, verbose_name='Invocations limit/min'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='retention_days',
            field=models.PositiveIntegerField(default=90, help_text='Global only, not changed per team.', verbose_name='Data retention (days)'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='skip_weekends',
            field=models.BooleanField(default=True, verbose_name='Skip weekends'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='sla_normal_hours',
            field=models.PositiveIntegerField(default=24, verbose_name='SLA normal, h'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='sla_urgent_hours',
            field=models.PositiveIntegerField(default=4, verbose_name='SLA urgent, h'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='slack_department_field_id',
            field=models.CharField(blank=True, default='', help_text="Optional. ID of the profile field the author's department is taken from. In Slack: org admin → Profile field manager → the field → ID like «Xf0123ABCDEF». Global only.", max_length=64, verbose_name='«Department» field in Slack'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='trigger_prefix',
            field=models.CharField(default='!', max_length=8, validators=[core.models.validate_trigger_prefix], verbose_name='Trigger prefix'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='updated_at',
            field=models.DateTimeField(auto_now=True, verbose_name='Updated'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='work_day_end',
            field=models.CharField(default='19:00', max_length=5, verbose_name='Work day end'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='work_day_start',
            field=models.CharField(default='10:00', max_length=5, verbose_name='Work day start'),
        ),
        migrations.AlterField(
            model_name='dutycalendar',
            name='calendar_id',
            field=models.CharField(help_text='E.g. c_abc123@group.calendar.google.com', max_length=255, verbose_name='Google Calendar ID'),
        ),
        migrations.AlterField(
            model_name='dutycalendar',
            name='is_active',
            field=models.BooleanField(default=True, verbose_name='Active'),
        ),
        migrations.AlterField(
            model_name='dutycalendar',
            name='is_default',
            field=models.BooleanField(default=False, help_text='Used when no rule has matched.', verbose_name='Default calendar'),
        ),
        migrations.AlterField(
            model_name='dutycalendar',
            name='name',
            field=models.CharField(max_length=150, verbose_name='Name'),
        ),
        migrations.AlterField(
            model_name='dutycalendar',
            name='sort_order',
            field=models.IntegerField(default=0, verbose_name='Sort order'),
        ),
        migrations.AlterField(
            model_name='dutycalendar',
            name='team',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='duty_calendars', to='core.team', verbose_name='Team'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='field_type',
            field=models.CharField(choices=[('select', 'Dropdown list')], default='select', help_text='Only the dropdown list is available for now.', max_length=16, verbose_name='Field type'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='help_text',
            field=models.CharField(blank=True, default='', max_length=300, verbose_name='Hint under the field'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='is_active',
            field=models.BooleanField(default=True, verbose_name='Active'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='is_revealed_only',
            field=models.BooleanField(default=False, help_text='The field is hidden until a rule reveals it. Do not enable it until a rule is created.', verbose_name='Show only by a rule'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='key',
            field=models.SlugField(help_text='Latin letters, no spaces. Analytics are computed by it. Not changed after the first answers — otherwise report history diverges. Empty — generated from the name.', max_length=40, verbose_name='Tag for reports'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='label',
            field=models.CharField(max_length=150, verbose_name='Name for the employee'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='required',
            field=models.BooleanField(default=False, verbose_name='Required'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='sort_order',
            field=models.IntegerField(default=0, verbose_name='Sort order'),
        ),
        migrations.AlterField(
            model_name='formfield',
            name='team',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='form_fields', to='core.team', verbose_name='Team'),
        ),
        migrations.AlterField(
            model_name='formfieldoption',
            name='field',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='options', to='core.formfield', verbose_name='Field'),
        ),
        migrations.AlterField(
            model_name='formfieldoption',
            name='is_active',
            field=models.BooleanField(default=True, verbose_name='Active'),
        ),
        migrations.AlterField(
            model_name='formfieldoption',
            name='label',
            field=models.CharField(max_length=150, verbose_name='Option name'),
        ),
        migrations.AlterField(
            model_name='formfieldoption',
            name='sort_order',
            field=models.IntegerField(default=0, verbose_name='Sort order'),
        ),
        migrations.AlterField(
            model_name='formfieldoption',
            name='value',
            field=models.SlugField(help_text='Latin letters, no spaces; not changed after the first answers. Empty — generated from the name.', max_length=40, verbose_name='Option tag'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='action',
            field=models.CharField(choices=[('show_field', 'Reveal form field')], max_length=20, verbose_name='Action'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='is_active',
            field=models.BooleanField(default=True, verbose_name='Active'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='logic',
            field=models.CharField(choices=[('all', 'All (AND)'), ('any', 'Any (OR)')], default='all', max_length=8, verbose_name='How to combine conditions'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='name',
            field=models.CharField(blank=True, default='', max_length=150, verbose_name='Rule name'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='sort_order',
            field=models.IntegerField(default=0, verbose_name='Sort order'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='target_field',
            field=models.ForeignKey(blank=True, help_text='Only for the «Reveal form field» action.', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='rules_as_target', to='core.formfield', verbose_name='Which field to reveal'),
        ),
        migrations.AlterField(
            model_name='formrule',
            name='team',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='form_rules', to='core.team', verbose_name='Team'),
        ),
        migrations.AlterField(
            model_name='formrulecondition',
            name='rule',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='conditions', to='core.formrule', verbose_name='Rule'),
        ),
        migrations.AlterField(
            model_name='formrulecondition',
            name='sort_order',
            field=models.IntegerField(default=0, verbose_name='Sort order'),
        ),
        migrations.AlterField(
            model_name='formrulecondition',
            name='when_field',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='conditions_as_field', to='core.formfield', verbose_name='Field'),
        ),
        migrations.AlterField(
            model_name='formrulecondition',
            name='when_option',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='conditions', to='core.formfieldoption', verbose_name='Option'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='created_at',
            field=models.DateTimeField(auto_now_add=True, verbose_name='Created'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='direction',
            field=models.CharField(choices=[('source->internal', 'Source → Internal'), ('internal->source', 'Internal → Source')], max_length=24, verbose_name='Direction'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='expected_file_ids',
            field=models.JSONField(blank=True, default=list, verbose_name='Expected source file_id'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='file_dst_ts',
            field=models.JSONField(blank=True, default=list, verbose_name='ts of internal messages with mirrored files'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='files_attempts',
            field=models.PositiveSmallIntegerField(default=0, verbose_name='Attachment copy attempts'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='files_error',
            field=models.TextField(blank=True, default='', verbose_name='Attachments error'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='files_status',
            field=models.CharField(blank=True, choices=[('pending', 'Pending / retrying'), ('ok', 'Attachments copied'), ('failed', 'Retries exhausted'), ('skipped', 'No attachments')], default='', max_length=16, verbose_name='Attachments status'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='files_uploaded',
            field=models.JSONField(blank=True, default=list, verbose_name='Already copied source file_id'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='request',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='mirror_events', to='core.request', verbose_name='Request'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='text_attempts',
            field=models.PositiveSmallIntegerField(default=0, verbose_name='Text delivery attempts'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='text_error',
            field=models.TextField(blank=True, default='', verbose_name='Text error'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='text_status',
            field=models.CharField(blank=True, choices=[('pending', 'Pending / retrying'), ('sending', 'Claimed, posting'), ('ok', 'Text delivered'), ('failed', 'Retries exhausted')], default='', max_length=16, verbose_name='Text status'),
        ),
        migrations.AlterField(
            model_name='processedevent',
            name='event_key',
            field=models.CharField(max_length=191, primary_key=True, serialize=False, verbose_name='Event key'),
        ),
        migrations.AlterField(
            model_name='processedevent',
            name='processed_at',
            field=models.DateTimeField(auto_now_add=True, db_index=True, verbose_name='Processed'),
        ),
        migrations.AlterField(
            model_name='request',
            name='answered_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Answered'),
        ),
        migrations.AlterField(
            model_name='request',
            name='answered_by_user_id',
            field=models.CharField(blank=True, default='', help_text='Who actually sent the answer.', max_length=32, verbose_name='Answered by (Slack ID)'),
        ),
        migrations.AlterField(
            model_name='request',
            name='author_department',
            field=models.CharField(blank=True, default='', max_length=128, verbose_name='Author (department)'),
        ),
        migrations.AlterField(
            model_name='request',
            name='author_name',
            field=models.CharField(blank=True, default='', max_length=128, verbose_name='Author (name from Slack)'),
        ),
        migrations.AlterField(
            model_name='request',
            name='author_user_id',
            field=models.CharField(max_length=32, verbose_name='Author (Slack ID)'),
        ),
        migrations.AlterField(
            model_name='request',
            name='closed_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Closed'),
        ),
        migrations.AlterField(
            model_name='request',
            name='created_at',
            field=models.DateTimeField(auto_now_add=True, verbose_name='Created'),
        ),
        migrations.AlterField(
            model_name='request',
            name='duty_user_id',
            field=models.CharField(blank=True, default='', max_length=32, verbose_name='Duty officer at creation (Slack ID)'),
        ),
        migrations.AlterField(
            model_name='request',
            name='duty_user_name',
            field=models.CharField(blank=True, default='', max_length=128, verbose_name='Duty officer at creation (name)'),
        ),
        migrations.AlterField(
            model_name='request',
            name='first_response_seconds',
            field=models.PositiveIntegerField(blank=True, help_text='Reaction time: from creation to the first answer.', null=True, verbose_name='Time to first response, s'),
        ),
        migrations.AlterField(
            model_name='request',
            name='last_activity_at',
            field=models.DateTimeField(blank=True, help_text='Used to compute auto-close on inactivity.', null=True, verbose_name='Last activity'),
        ),
        migrations.AlterField(
            model_name='request',
            name='last_clarify_at',
            field=models.DateTimeField(blank=True, help_text='When the team sent «Ask the author to clarify». After a clarification a separate auto-close timer applies.', null=True, verbose_name='Last clarification'),
        ),
        migrations.AlterField(
            model_name='request',
            name='question_text',
            field=models.TextField(verbose_name='Question text'),
        ),
        migrations.AlterField(
            model_name='request',
            name='routed_calendar',
            field=models.ForeignKey(blank=True, help_text='The calendar the duty officer was found in.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='requests', to='core.dutycalendar', verbose_name='Matched duty calendar'),
        ),
        migrations.AlterField(
            model_name='request',
            name='sla_breach_notified_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Breach notification'),
        ),
        migrations.AlterField(
            model_name='request',
            name='sla_deadline',
            field=models.DateTimeField(blank=True, null=True, verbose_name='SLA deadline'),
        ),
        migrations.AlterField(
            model_name='request',
            name='source_invocation_ts',
            field=models.CharField(max_length=32, verbose_name='Source invocation ts (message with !trigger)'),
        ),
        migrations.AlterField(
            model_name='request',
            name='source_root_ts',
            field=models.CharField(max_length=32, verbose_name='Source root ts (thread root)'),
        ),
        migrations.AlterField(
            model_name='request',
            name='status',
            field=models.CharField(choices=[('open', 'Open'), ('answered', 'Answered'), ('closed', 'Closed')], default='open', max_length=16, verbose_name='Status'),
        ),
        migrations.AlterField(
            model_name='request',
            name='team',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='requests', to='core.team', verbose_name='Team'),
        ),
        migrations.AlterField(
            model_name='request',
            name='urgency',
            field=models.CharField(choices=[('normal', 'Normal'), ('urgent', 'Urgent')], default='normal', max_length=16, verbose_name='Urgency'),
        ),
        migrations.AlterField(
            model_name='request',
            name='zone',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='requests', to='core.zone', verbose_name='Responsibility domain'),
        ),
        migrations.AlterField(
            model_name='requestfieldanswer',
            name='field',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='core.formfield', verbose_name='Field (reference)'),
        ),
        migrations.AlterField(
            model_name='requestfieldanswer',
            name='field_key',
            field=models.SlugField(max_length=40, verbose_name='Field tag (snapshot)'),
        ),
        migrations.AlterField(
            model_name='requestfieldanswer',
            name='field_label',
            field=models.CharField(max_length=150, verbose_name='Field name (snapshot)'),
        ),
        migrations.AlterField(
            model_name='requestfieldanswer',
            name='option',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='core.formfieldoption', verbose_name='Option (reference)'),
        ),
        migrations.AlterField(
            model_name='requestfieldanswer',
            name='request',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='field_answers', to='core.request', verbose_name='Request'),
        ),
        migrations.AlterField(
            model_name='requestfieldanswer',
            name='value_key',
            field=models.SlugField(blank=True, default='', max_length=40, verbose_name='Option tag (snapshot)'),
        ),
        migrations.AlterField(
            model_name='requestfieldanswer',
            name='value_label',
            field=models.CharField(blank=True, default='', max_length=150, verbose_name='Option name (snapshot)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='auto_close_clarify_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Bot settings» is used.', null=True, verbose_name='Auto-close after clarification, h'),
        ),
        migrations.AlterField(
            model_name='team',
            name='auto_close_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Bot settings» is used.', null=True, verbose_name='Auto-close after answer, h'),
        ),
        migrations.AlterField(
            model_name='team',
            name='created_at',
            field=models.DateTimeField(auto_now_add=True, verbose_name='Created'),
        ),
        migrations.AlterField(
            model_name='team',
            name='created_by',
            field=models.CharField(max_length=32, verbose_name='Created by (Slack ID)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='duty_tz',
            field=models.CharField(default='Europe/Moscow', help_text='For example, «Europe/Moscow». Used to compute the current duty officer from the calendar.', max_length=64, verbose_name='Time zone'),
        ),
        migrations.AlterField(
            model_name='team',
            name='internal_channel_id',
            field=models.CharField(help_text='Private channel the bot mirrors requests to. In Slack: channel → «About this channel» → copy the ID like «C0123ABCDEF» at the bottom.', max_length=32, unique=True, verbose_name='Team internal channel'),
        ),
        migrations.AlterField(
            model_name='team',
            name='is_active',
            field=models.BooleanField(default=True, verbose_name='Active'),
        ),
        migrations.AlterField(
            model_name='team',
            name='rate_limit_per_user_per_min',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Bot settings» is used.', null=True, verbose_name='Invocations limit/min'),
        ),
        migrations.AlterField(
            model_name='team',
            name='skip_weekends',
            field=models.BooleanField(blank=True, help_text='Empty — the global value from «Bot settings» is used.', null=True, verbose_name='Skip weekends'),
        ),
        migrations.AlterField(
            model_name='team',
            name='sla_normal_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Bot settings» is used.', null=True, verbose_name='SLA, normal request (h)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='sla_urgent_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Bot settings» is used.', null=True, verbose_name='SLA, urgent request (h)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='trigger',
            field=models.CharField(help_text="Word typed after «!». For example: «it» → «!it laptop broke» (or mentioning the bot: «@bot trigger question») — the bot opens a request and mirrors it into the team's private channel.", max_length=32, unique=True, verbose_name='Trigger word'),
        ),
        migrations.AlterField(
            model_name='team',
            name='trigger_prefix',
            field=models.CharField(blank=True, default='', help_text='Empty — the global value from «Bot settings» is used.', max_length=8, validators=[core.models.validate_trigger_prefix], verbose_name='Trigger prefix'),
        ),
        migrations.AlterField(
            model_name='team',
            name='updated_at',
            field=models.DateTimeField(auto_now=True, verbose_name='Updated'),
        ),
        migrations.AlterField(
            model_name='team',
            name='work_day_end',
            field=models.CharField(blank=True, default='', help_text='Empty — the global value from «Bot settings» is used.', max_length=5, verbose_name='Work day end'),
        ),
        migrations.AlterField(
            model_name='team',
            name='work_day_start',
            field=models.CharField(blank=True, default='', help_text='Empty — the global value from «Bot settings» is used.', max_length=5, verbose_name='Work day start'),
        ),
        migrations.AlterField(
            model_name='teamadmin',
            name='created_at',
            field=models.DateTimeField(auto_now_add=True, verbose_name='Created'),
        ),
        migrations.AlterField(
            model_name='teamadmin',
            name='team',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='admins', to='core.team', verbose_name='Team'),
        ),
        migrations.AlterField(
            model_name='teammembership',
            name='team',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='memberships', to='core.team', verbose_name='Team'),
        ),
        migrations.AlterField(
            model_name='teammembership',
            name='user',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='team_memberships', to=settings.AUTH_USER_MODEL, verbose_name='User'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='duty_calendar',
            field=models.ForeignKey(blank=True, help_text='The duty officer for this domain is taken from this calendar.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='zones', to='core.dutycalendar', verbose_name='Duty calendar'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='is_active',
            field=models.BooleanField(default=True, verbose_name='Active'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='name',
            field=models.CharField(max_length=128, verbose_name='Name'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='sort_order',
            field=models.IntegerField(default=0, verbose_name='Sort order'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='team',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='zones', to='core.team', verbose_name='Team'),
        ),
    ]
