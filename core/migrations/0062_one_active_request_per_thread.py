from django.db import migrations, models

from ._active_threads import conflicting_requests


def check_active_threads(apps, schema_editor):
    requests = apps.get_model("core", "Request").objects.using(schema_editor.connection.alias)
    conflicts = sum(1 for _ in conflicting_requests(requests))
    if conflicts:
        raise RuntimeError(
            f"Found {conflicts} Slack threads with multiple active requests. "
            "Run manage.py review_request_routes, review both destinations and close superseded "
            "requests before retrying. No requests have been removed."
        )


class Migration(migrations.Migration):
    dependencies = [("core", "0061_resolution_workflow")]

    operations = [
        migrations.RunPython(check_active_threads, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="request",
            constraint=models.UniqueConstraint(
                fields=("source_channel_id", "source_root_ts"),
                condition=models.Q(status__in=["open", "answered"]),
                name="uniq_active_request_per_thread",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="request",
            name="uniq_active_request_per_thread_team",
        ),
    ]
