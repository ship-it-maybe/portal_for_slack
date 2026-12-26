import django.db.models.deletion
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def protect_resolution_history(apps, schema_editor):
    alias = schema_editor.connection.alias
    for name in ("Request", "Team"):
        if apps.get_model("core", name).objects.using(alias).filter(resolution_workflow=True).exists():
            raise IrreversibleError("Resolution tracking is in use. Preserve the schema and its work history.")


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0060_admin_usability_copy'),
    ]

    operations = [
        migrations.AddField(
            model_name='request',
            name='assignee_user_id',
            field=models.CharField(blank=True, db_default='', default='', max_length=32, verbose_name='Current assignee (Slack ID)'),
        ),
        migrations.AddField(
            model_name='request',
            name='cancellation_reason',
            field=models.CharField(blank=True, choices=[('duplicate', 'Duplicate request'), ('withdrawn', 'Request withdrawn')], db_default='', default='', max_length=16, verbose_name='Reason for cancellation'),
        ),
        migrations.AddField(
            model_name='request',
            name='card_refresh_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Pending Slack update'),
        ),
        migrations.AddField(
            model_name='request',
            name='idle_reminded_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Inactivity reminder'),
        ),
        migrations.AddField(
            model_name='request',
            name='internal_channel_id',
            field=models.CharField(blank=True, db_default='', default='', max_length=32, verbose_name='Team channel at creation'),
        ),
        migrations.AddField(
            model_name='request',
            name='next_update_on',
            field=models.DateField(blank=True, null=True, verbose_name='Next update'),
        ),
        migrations.AddField(
            model_name='request',
            name='question_addition',
            field=models.TextField(blank=True, db_default='', default='', verbose_name='Details added in the form'),
        ),
        migrations.AddField(
            model_name='request',
            name='replacement_user_id',
            field=models.CharField(blank=True, db_default='', default='', max_length=32, verbose_name='Proposed replacement (Slack ID)'),
        ),
        migrations.AddField(
            model_name='request',
            name='requested_by_user_id',
            field=models.CharField(blank=True, db_default='', default='', max_length=32, verbose_name='Submitted by (Slack ID)'),
        ),
        migrations.AddField(
            model_name='request',
            name='resolution_ts',
            field=models.CharField(blank=True, db_default='', default='', max_length=32, verbose_name='Solution message in Slack'),
        ),
        migrations.AddField(
            model_name='request',
            name='resolution_workflow',
            field=models.BooleanField(db_default=False, default=False, verbose_name='Track requests until resolution'),
        ),
        migrations.AddField(
            model_name='request',
            name='resolved_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Resolution recorded at'),
        ),
        migrations.AddField(
            model_name='request',
            name='resolved_by_user_id',
            field=models.CharField(blank=True, db_default='', default='', max_length=32, verbose_name='Resolved by (Slack ID)'),
        ),
        migrations.AddField(
            model_name='request',
            name='share_source_context',
            field=models.BooleanField(db_default=True, default=True, verbose_name='Show original question to team'),
        ),
        migrations.AddField(
            model_name='request',
            name='source_status_ts',
            field=models.CharField(blank=True, db_default='', default='', max_length=32, verbose_name='Source status message'),
        ),
        migrations.AddField(
            model_name='request',
            name='waiting_for',
            field=models.CharField(blank=True, choices=[('author', 'Author'), ('partner', 'Partner')], db_default='', default='', max_length=16, verbose_name='Waiting for'),
        ),
        migrations.AddField(
            model_name='request',
            name='work_period',
            field=models.PositiveIntegerField(db_default=1, default=1, verbose_name='Current work period'),
        ),
        migrations.AddField(
            model_name='requestepisode',
            name='breach_notified_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Breach notification'),
        ),
        migrations.AddField(
            model_name='requestepisode',
            name='ended_by_user_id',
            field=models.CharField(blank=True, db_default='', default='', max_length=32, verbose_name='Ended by (Slack ID)'),
        ),
        migrations.AddField(
            model_name='requestepisode',
            name='first_response_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='First reply'),
        ),
        migrations.AddField(
            model_name='requestepisode',
            name='resolution_ts',
            field=models.CharField(blank=True, db_default='', default='', max_length=32, verbose_name='Solution message in Slack'),
        ),
        migrations.AddField(
            model_name='team',
            name='resolution_workflow',
            field=models.BooleanField(db_default=False, default=False, help_text='New requests only. The deadline runs until the assignee marks a solution. After five silent days the bot reminds the assignee instead of closing the request.', verbose_name='Track requests until resolution'),
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='text_status',
            field=models.CharField(blank=True, choices=[('pending', 'Pending / retrying'), ('sending', 'Claimed, posting'), ('ok', 'Text delivered'), ('skipped', 'Delivery skipped'), ('failed', 'Retries exhausted')], default='', max_length=16, verbose_name='Text status'),
        ),
        migrations.AlterField(
            model_name='request',
            name='status',
            field=models.CharField(choices=[('open', 'Open'), ('answered', 'Answered'), ('resolved', 'Resolved'), ('closed', 'Closed')], default='open', max_length=16, verbose_name='Status'),
        ),
        migrations.CreateModel(
            name='RequestHandover',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('work_period', models.PositiveIntegerField()),
                ('previous_user_id', models.CharField(blank=True, max_length=32)),
                ('assignee_user_id', models.CharField(max_length=32)),
                ('accepted_at', models.DateTimeField(auto_now_add=True)),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='handovers', to='core.request')),
            ],
        ),
        migrations.CreateModel(
            name='ResolutionDelivery',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('work_period', models.PositiveIntegerField()),
                ('actor_user_id', models.CharField(max_length=32)),
                ('is_solution', models.BooleanField(default=True)),
                ('waiting_for', models.CharField(blank=True, default='', max_length=16)),
                ('next_update_on', models.DateField(null=True)),
                ('message_ts', models.CharField(blank=True, default='', max_length=32)),
                ('remaining_file_ids', models.JSONField(default=list)),
                ('claimed_at', models.DateTimeField(null=True)),
                ('uncertain', models.BooleanField(default=False)),
                ('request', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='delivery', to='core.request')),
            ],
        ),
        migrations.RunPython(migrations.RunPython.noop, protect_resolution_history),
    ]
