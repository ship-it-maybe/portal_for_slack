import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('core', '0058_request_closed_notice_channel_id_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='TeamGroupMembership',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('group', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name='team_memberships',
                    to='auth.group', verbose_name='Group',
                )),
                ('team', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name='group_memberships',
                    to='core.team', verbose_name='Team',
                )),
            ],
            options={
                'verbose_name': 'Team group (admin access)',
                'verbose_name_plural': 'Team groups (admin access)',
                'constraints': [models.UniqueConstraint(fields=('group', 'team'), name='uniq_team_group_membership')],
            },
        ),
    ]
