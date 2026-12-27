from django.db import migrations, models


def preserve_existing_policy(apps, schema_editor):
    apps.get_model("core", "Team").objects.using(schema_editor.connection.alias).update(auto_close_unanswered=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0062_one_active_request_per_thread")]

    operations = [
        migrations.AddField(
            model_name="team", name="auto_close_unanswered",
            field=models.BooleanField(
                default=False, db_default=False,
                verbose_name="Close unanswered requests automatically",
                help_text="In answer mode, also close unanswered questions after the inactivity timer. "
                          "Leave off to keep them open. Waiting for clarification uses its own timer.",
            ),
        ),
        migrations.RunPython(preserve_existing_policy, migrations.RunPython.noop),
    ]
