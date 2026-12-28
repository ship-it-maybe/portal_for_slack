"""Upgrade from 0060 while previous Bolt and worker instances can still write."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.exceptions import IrreversibleError


@pytest.mark.django_db(transaction=True)
def test_rolling_upgrade_and_rollback_preserve_real_answers():
    """Django model defaults alone are dropped in SQL, breaking inserts from old pods."""
    base = [("core", "0060_admin_usability_copy")]
    executor = MigrationExecutor(connection)
    head = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(base)
        old = executor.loader.project_state(base).apps
        Team = old.get_model("core", "Team")
        Request = old.get_model("core", "Request")
        Episode = old.get_model("core", "RequestEpisode")
        team = Team.objects.create(trigger="testold", internal_channel_id="CO", created_by="U0")
        fields = dict(team=team, source_channel_id="CO", source_invocation_ts="1.0",
                      author_user_id="U0", question_text="keep", status="answered")
        Calendar = old.get_model("core", "DutyCalendar")
        old_calendar = Calendar.objects.create(team=team, name="Main", calendar_id="demo", is_default=True)
        before = Request.objects.create(source_root_ts="1.0", **fields)
        MigrationExecutor(connection).migrate(head)
        new = MigrationExecutor(connection).loader.project_state(head).apps
        current = new.get_model("core", "Request")
        assert current.objects.get(pk=before.pk).resolved_at is None
        assert current.objects.get(pk=before.pk).additional_duty_user_ids == []
        calendars = new.get_model("core", "DutyCalendar").objects
        assert calendars.get(pk=old_calendar.pk).shared_role == ""
        second = Calendar.objects.create(team=team, name="Second", calendar_id="demo-2")
        assert calendars.get(pk=second.pk).shared_role == ""
        Team.objects.create(trigger="testnew", internal_channel_id="CN", created_by="U0")
        after = Request.objects.create(source_root_ts="2.0", **fields)
        Episode.objects.create(request=after, seq=1, kind="initial", started_at=after.created_at)
        assert not current.objects.get(pk=after.pk).resolution_workflow
        assert current.objects.get(pk=after.pk).additional_duty_user_ids == []
        MigrationExecutor(connection).migrate(base)
        assert Request.objects.filter(team=team, status="answered", question_text="keep").count() == 2
        MigrationExecutor(connection).migrate(head)
        current.objects.filter(pk=after.pk).update(resolution_workflow=True)
        with pytest.raises(IrreversibleError):
            MigrationExecutor(connection).migrate(base)
        # Later additive columns have already rolled back when 0061 stops the downgrade.
        assert current.objects.values_list("resolution_workflow", flat=True).get(pk=after.pk)
    finally:
        MigrationExecutor(connection).migrate(head)
