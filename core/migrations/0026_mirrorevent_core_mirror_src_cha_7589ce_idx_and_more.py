from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('core', '0025_i18n_field_labels'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='mirrorevent',
            index=models.Index(fields=['src_channel_id', 'src_ts'], name='core_mirror_src_cha_7589ce_idx'),
        ),
        AddIndexConcurrently(
            model_name='mirrorevent',
            index=models.Index(fields=['dst_ts', 'created_at'], name='core_mirror_dst_ts_4dfa88_idx'),
        ),
        AddIndexConcurrently(
            model_name='mirrorevent',
            index=models.Index(fields=['files_status', 'created_at'], name='core_mirror_files_s_c6945a_idx'),
        ),
        AddIndexConcurrently(
            model_name='mirrorevent',
            index=models.Index(fields=['text_status'], name='core_mirror_text_st_7633bf_idx'),
        ),
        AddIndexConcurrently(
            model_name='request',
            index=models.Index(fields=['team', 'status', 'last_activity_at'], name='core_reques_team_id_1aceba_idx'),
        ),
    ]
