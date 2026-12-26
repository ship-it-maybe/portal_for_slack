import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0026_mirrorevent_core_mirror_src_cha_7589ce_idx_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='DutyMember',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('slack_user_id', models.CharField(max_length=32, verbose_name='Slack ID')),
                ('display_name', models.CharField(blank=True, default='', max_length=150, verbose_name='Display name')),
                ('is_active', models.BooleanField(default=True, verbose_name='Active')),
                ('team', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='duty_members', to='core.team', verbose_name='Team')),
            ],
            options={
                'verbose_name': 'Duty member',
                'verbose_name_plural': 'Duty members',
                'ordering': ['team', 'display_name'],
            },
        ),
        migrations.CreateModel(
            name='DutyRosterEntry',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('date', models.DateField(verbose_name='Date')),
                ('role', models.SlugField(default='default', help_text='For different duty branches (e.g. «sos» — emergencies, «day» — the day shift). «default» — the regular duty officer.', max_length=32, verbose_name='Role')),
                ('member', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='roster_entries', to='core.dutymember', verbose_name='Duty member')),
                ('team', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='duty_roster_entries', to='core.team', verbose_name='Team')),
            ],
            options={
                'verbose_name': 'Duty roster entry',
                'verbose_name_plural': 'Duty roster',
                'ordering': ['team', '-date', 'role'],
            },
        ),
        migrations.AddConstraint(
            model_name='dutymember',
            constraint=models.UniqueConstraint(fields=('team', 'slack_user_id'), name='uniq_duty_member_team_slack_user_id'),
        ),
        migrations.AddConstraint(
            model_name='dutyrosterentry',
            constraint=models.UniqueConstraint(fields=('team', 'date', 'role'), name='uniq_duty_roster_team_date_role'),
        ),
    ]
