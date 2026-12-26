from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0002_request_author_analytics'),
    ]

    operations = [
        migrations.RenameIndex(
            model_name='request',
            new_name='core_reques_team_id_651d0c_idx',
            old_name='core_reques_team_id_status_idx',
        ),
        migrations.RenameIndex(
            model_name='request',
            new_name='core_reques_status_0ed082_idx',
            old_name='core_reques_status_sla_idx',
        ),
        migrations.RenameIndex(
            model_name='request',
            new_name='core_reques_interna_80f84b_idx',
            old_name='core_reques_int_ts_idx',
        ),
        migrations.RenameIndex(
            model_name='request',
            new_name='core_reques_source__d8f113_idx',
            old_name='core_reques_src_idx',
        ),
        migrations.AlterField(
            model_name='mirrorevent',
            name='id',
            field=models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID'),
        ),
        migrations.AlterField(
            model_name='request',
            name='id',
            field=models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID'),
        ),
        migrations.AlterField(
            model_name='team',
            name='id',
            field=models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID'),
        ),
        migrations.AlterField(
            model_name='teamadmin',
            name='id',
            field=models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='id',
            field=models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID'),
        ),
    ]
