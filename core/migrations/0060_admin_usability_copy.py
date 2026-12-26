import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('core', '0059_teamgroupmembership'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name='team',
            name='duty_sheet_url',
            field=models.URLField(blank=True, default='', help_text='Published CSV link or private Google Sheets link. Private sheets require access for the connected Google account. Synced hourly.', verbose_name='Duty schedule — Google Sheets link'),
        ),
        migrations.AlterModelOptions(
            name='dutyrosterentry',
            options={'ordering': ['team', '-date', 'role'], 'verbose_name': 'Duty shift', 'verbose_name_plural': 'Duty schedule'},
        ),
        migrations.AlterModelOptions(
            name='intaketemplate',
            options={'ordering': ['team', 'key'], 'verbose_name': 'Reply template', 'verbose_name_plural': 'Reply templates'},
        ),
        migrations.AlterModelOptions(
            name='teamgroupmembership',
            options={'verbose_name': 'Group team access', 'verbose_name_plural': 'Group team access'},
        ),
        migrations.AlterModelOptions(
            name='teammembership',
            options={'verbose_name': 'Employee team access', 'verbose_name_plural': 'Employee team access'},
        ),
        migrations.AlterModelOptions(
            name='zone',
            options={'ordering': ['team', 'sort_order', 'name'], 'verbose_name': 'Topic', 'verbose_name_plural': 'Topics'},
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='auto_close_clarify_hours',
            field=models.PositiveIntegerField(default=24, help_text='Applies while the team is waiting for the author to clarify the request.', verbose_name='Auto-close while awaiting clarification (hours)'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='auto_close_hours',
            field=models.PositiveIntegerField(default=48, verbose_name='Auto-close after an answer (hours)'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='downtime_message',
            field=models.TextField(default=":warning: We're experiencing technical issues. Please contact your support team directly until this is resolved.", help_text='Only the author sees this reply while downtime mode is enabled. Maximum 3000 characters.', verbose_name='Downtime message'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='downtime_mode',
            field=models.BooleanField(default=False, help_text='While enabled, commands for all teams receive only the message below. The bot does not open the request form or create and forward new requests.', verbose_name='Downtime mode'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_alert_channel_id',
            field=models.CharField(blank=True, default='', help_text='Slack channel ID for failure alerts and the weekly digest, for example C0123ABCDEF. Leave empty to use OPS_ALERT_CHANNEL_ID from the service environment.', max_length=32, verbose_name='Notifications channel Slack ID'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='ops_alerts_enabled',
            field=models.BooleanField(default=False, help_text='Failure alerts for background tasks and message delivery, checked hourly.', verbose_name='Failure notifications enabled'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='rate_limit_per_user_per_min',
            field=models.PositiveIntegerField(default=10, verbose_name='Commands per minute'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='sla_normal_hours',
            field=models.PositiveIntegerField(default=24, verbose_name='Response SLA for normal requests (working hours)'),
        ),
        migrations.AlterField(
            model_name='botsettings',
            name='sla_urgent_hours',
            field=models.PositiveIntegerField(default=4, verbose_name='Response SLA for urgent requests (working hours)'),
        ),
        migrations.AlterField(
            model_name='dutyrosterentry',
            name='member',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='roster_entries', to='core.dutymember', verbose_name='Duty officer'),
        ),
        migrations.AlterField(
            model_name='dutyrosterentry',
            name='role',
            field=models.SlugField(default='default', help_text='Role identifier, for example «sos» for emergencies or «day» for the day shift. «default» is the regular duty role.', max_length=32, verbose_name='Duty role'),
        ),
        migrations.AlterField(
            model_name='dutyrosterentry',
            name='source',
            field=models.CharField(choices=[('manual', 'Manual'), ('gcal', 'Google Calendar sync'), ('sheet', 'Google Sheets sync')], default='manual', help_text='Manual shifts are not changed by synchronization. Calendar and Sheets synchronization each create, update and delete only shifts from their own source.', max_length=16, verbose_name='Source'),
        ),
        migrations.AlterField(
            model_name='intakeoutcomelog',
            name='message_ts',
            field=models.CharField(blank=True, default='', help_text='Slack timestamp of the message that opened request routing, if known.', max_length=32, verbose_name='Message ts'),
        ),
        migrations.AlterField(
            model_name='intakeoutcomelog',
            name='outcome_type',
            field=models.CharField(choices=[('mirror', 'Create a request'), ('stub_link', 'Show a channel link'), ('duty_ping', 'Notify the duty officer'), ('suggest', 'Show a saved reply')], max_length=16, verbose_name='Bot action'),
        ),
        migrations.AlterField(
            model_name='intakeoutcomelog',
            name='source_channel_id',
            field=models.CharField(blank=True, default='', max_length=32, verbose_name='Request channel Slack ID'),
        ),
        migrations.AlterField(
            model_name='intakeoutcomelog',
            name='zone',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='outcome_logs', to='core.zone', verbose_name='Topic'),
        ),
        migrations.AlterField(
            model_name='intakepath',
            name='description',
            field=models.CharField(blank=True, default='', help_text='Short description below the request type name in Slack.', max_length=255, verbose_name='Description'),
        ),
        migrations.AlterField(
            model_name='intakepath',
            name='duty_calendar',
            field=models.ForeignKey(blank=True, help_text='For mirrored requests when the schedule has no duty officer for this role and date.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='intake_paths', to='core.dutycalendar', verbose_name='Fallback duty calendar'),
        ),
        migrations.AlterField(
            model_name='intakepath',
            name='duty_role',
            field=models.SlugField(blank=True, default='', help_text='Role in the duty schedule, for example default. Required for «Notify the duty officer»; that action uses the schedule only. Mirrored requests can also use a calendar fallback.', max_length=32, verbose_name='Duty role'),
        ),
        migrations.AlterField(
            model_name='intakepath',
            name='is_urgent_flow',
            field=models.BooleanField(default=False, help_text='For «Create a request», selects «Urgent» in the request form. The user can turn it off. Does not affect actions that do not create a request.', verbose_name='Urgent by default'),
        ),
        migrations.AlterField(
            model_name='intakepath',
            name='name',
            field=models.CharField(help_text='Request type name shown at the first step in Slack.', max_length=128, verbose_name='Name'),
        ),
        migrations.AlterField(
            model_name='intakepath',
            name='outcome_type',
            field=models.CharField(blank=True, choices=[('mirror', 'Create a request'), ('stub_link', 'Show a channel link'), ('duty_ping', 'Notify the duty officer'), ('suggest', 'Show a saved reply')], default='', help_text='Optional. Select an action to skip topic selection for this request type. Leave empty to let the user choose a topic.', max_length=16, verbose_name='Bot action without topic selection'),
        ),
        migrations.AlterField(
            model_name='intakepath',
            name='target_channel_id',
            field=models.CharField(blank=True, default='', help_text='Enter a Slack channel ID, for example C0123ABCDEF, not a URL. Find it at the bottom of the channel details in Slack. For «Show a channel link», the bot shows a link without posting in that channel. Put links to documents in the reply text.', max_length=32, verbose_name='Slack channel ID for the link'),
        ),
        migrations.AlterField(
            model_name='intakepath',
            name='template',
            field=models.ForeignKey(blank=True, help_text='Reply text for the selected bot action. The template can include the supported variables.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='intake_paths', to='core.intaketemplate', verbose_name='Reply template'),
        ),
        migrations.AlterField(
            model_name='intaketemplate',
            name='key',
            field=models.SlugField(help_text='Internal name for finding the template in the list. Users see the reply text, not this name.', max_length=64, verbose_name='Key'),
        ),
        migrations.AlterField(
            model_name='intaketemplate',
            name='text',
            field=models.TextField(help_text='Reply shown to the user. Supported variables: {duty_mention}, {channel_link}, {user}. Other variable names are rejected when saving. Paste links to documents or boards directly into this text.', verbose_name='Reply text'),
        ),
        migrations.AlterField(
            model_name='oidcidentity',
            name='user',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='oidc_identities', to=settings.AUTH_USER_MODEL, verbose_name='Employee'),
        ),
        migrations.AlterField(
            model_name='request',
            name='first_response_seconds',
            field=models.PositiveIntegerField(blank=True, help_text='Time from request creation to the first answer.', null=True, verbose_name='Time to first answer (seconds)'),
        ),
        migrations.AlterField(
            model_name='request',
            name='last_clarify_at',
            field=models.DateTimeField(blank=True, help_text='When the team last asked the author for clarification. A separate auto-close timer applies while waiting for a reply.', null=True, verbose_name='Last clarification'),
        ),
        migrations.AlterField(
            model_name='request',
            name='zone',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='requests', to='core.zone', verbose_name='Topic'),
        ),
        migrations.AlterField(
            model_name='team',
            name='auto_close_clarify_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='Auto-close while awaiting clarification (hours)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='auto_close_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='Auto-close after an answer (hours)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='duty_tz',
            field=models.CharField(default='UTC', help_text='For example, Europe/Berlin. Sets the local date and time used to find the duty officer.', max_length=64, verbose_name='Time zone'),
        ),
        migrations.AlterField(
            model_name='team',
            name='internal_channel_id',
            field=models.CharField(help_text='Enter a Slack channel ID, for example C0123ABCDEF, not a URL. Open the channel details in Slack and copy the channel ID at the bottom. The bot sends requests to this channel.', max_length=32, unique=True, verbose_name='Team channel Slack ID'),
        ),
        migrations.AlterField(
            model_name='team',
            name='rate_limit_per_user_per_min',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='Commands per minute'),
        ),
        migrations.AlterField(
            model_name='team',
            name='sla_normal_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='Response SLA for normal requests (working hours)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='sla_urgent_hours',
            field=models.PositiveIntegerField(blank=True, help_text='Empty — the global value from «Global settings» is used.', null=True, verbose_name='Response SLA for urgent requests (working hours)'),
        ),
        migrations.AlterField(
            model_name='team',
            name='trigger',
            field=models.CharField(help_text='Command word without a prefix or bot mention. For example, enter «it» for «!it laptop broke» or «@bot it laptop broke». The prefix is configured separately.', max_length=32, unique=True, verbose_name='Trigger word'),
        ),
        migrations.AlterField(
            model_name='teamgroupmembership',
            name='group',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='team_memberships', to='auth.group', verbose_name='Access group'),
        ),
        migrations.AlterField(
            model_name='teammembership',
            name='user',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='team_memberships', to=settings.AUTH_USER_MODEL, verbose_name='Employee'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='description',
            field=models.CharField(blank=True, default='', help_text='Short description below the topic name in Slack.', max_length=255, verbose_name='Description'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='duty_calendar',
            field=models.ForeignKey(blank=True, help_text='For mirrored requests when the schedule has no duty officer for this role and date.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='zones', to='core.dutycalendar', verbose_name='Fallback duty calendar'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='duty_role',
            field=models.SlugField(blank=True, default='', help_text='Role in the duty schedule, for example default. Required for «Notify the duty officer»; that action uses the schedule only. Mirrored requests can also use a calendar fallback.', max_length=32, verbose_name='Duty role'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='intake_path',
            field=models.ForeignKey(blank=True, help_text='The request type that contains this topic. Leave empty for a team that uses topics without request types.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='zones', to='core.intakepath', verbose_name='Request type'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='name',
            field=models.CharField(help_text='Shown to the user as a topic or department name in Slack.', max_length=128, verbose_name='Name'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='outcome_type',
            field=models.CharField(choices=[('mirror', 'Create a request'), ('stub_link', 'Show a channel link'), ('duty_ping', 'Notify the duty officer'), ('suggest', 'Show a saved reply')], default='mirror', help_text='What the bot does when the user selects this topic.', max_length=16, verbose_name='Bot action'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='parent',
            field=models.ForeignKey(blank=True, help_text='Select a topic to make this row its department. The department inherits the bot action; its duty role can be set separately.', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='children', to='core.zone', verbose_name='Parent topic'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='target_channel_id',
            field=models.CharField(blank=True, default='', help_text='Enter a Slack channel ID, for example C0123ABCDEF, not a URL. Find it at the bottom of the channel details in Slack. For «Show a channel link», the bot shows a link without posting in that channel. Put links to documents in the reply text.', max_length=32, verbose_name='Slack channel ID for the link'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='template',
            field=models.ForeignKey(blank=True, help_text='Reply text for the selected bot action. The template can include the supported variables.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='zones', to='core.intaketemplate', verbose_name='Reply template'),
        ),
        migrations.AlterConstraint(
            model_name='zone',
            name='uniq_zone_team_path_name',
            constraint=models.UniqueConstraint(fields=('team', 'intake_path', 'name'), name='uniq_zone_team_path_name', violation_error_message='A topic with this name already exists in this request type.'),
        ),
        migrations.AlterConstraint(
            model_name='zone',
            name='uniq_zone_team_legacy_name',
            constraint=models.UniqueConstraint(condition=models.Q(('intake_path__isnull', True)), fields=('team', 'name'), name='uniq_zone_team_legacy_name', violation_error_message='A topic without a request type already has this name in this team.'),
        ),
    ]
