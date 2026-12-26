import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0057_duty_tz_default_utc'),
    ]

    operations = [
        migrations.AddField(
            model_name='request',
            name='closed_notice_channel_id',
            field=models.CharField(blank=True, default='', max_length=32, verbose_name='Closed-thread notice channel'),
        ),
        migrations.AddField(
            model_name='request',
            name='closed_notice_ts',
            field=models.CharField(blank=True, default='', max_length=32, verbose_name='Closed-thread notice ts'),
        ),
        migrations.CreateModel(
            name='RequestEpisode',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('seq', models.PositiveIntegerField(verbose_name='Number')),
                ('kind', models.CharField(choices=[('initial', 'Opened'), ('reopen', 'Reopened')], max_length=16, verbose_name='Kind')),
                ('started_at', models.DateTimeField(verbose_name='Started')),
                ('sla_deadline', models.DateTimeField(blank=True, null=True, verbose_name='SLA deadline')),
                ('actor_user_id', models.CharField(blank=True, default='', max_length=32, verbose_name='Reopened by')),
                ('ended_at', models.DateTimeField(blank=True, null=True, verbose_name='Ended')),
                ('end_reason', models.CharField(blank=True, default='', max_length=32, verbose_name='End reason')),
                ('request', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='episodes', to='core.request', verbose_name='Request')),
            ],
            options={
                'verbose_name': 'Work period',
                'verbose_name_plural': 'Work periods',
                'ordering': ['request', 'seq'],
                'constraints': [models.UniqueConstraint(fields=('request', 'seq'), name='uniq_episode_seq_per_request')],
            },
        ),
    ]
