from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0006_request_answered_by_user_id_and_more'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='request',
            index=models.Index(fields=['team', 'created_at'], name='core_reques_team_id_c4042c_idx'),
        ),
        migrations.AddIndex(
            model_name='request',
            index=models.Index(fields=['team', 'status', 'created_at'], name='core_reques_team_id_308c56_idx'),
        ),
        migrations.AddIndex(
            model_name='request',
            index=models.Index(fields=['answered_by_user_id'], name='core_reques_answere_27d81c_idx'),
        ),
        migrations.AddIndex(
            model_name='request',
            index=models.Index(fields=['duty_user_id'], name='core_reques_duty_us_4f8c01_idx'),
        ),
    ]
