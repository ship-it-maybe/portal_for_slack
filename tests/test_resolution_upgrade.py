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
        before = Request.objects.create(source_root_ts="1.0", **fields)
        MigrationExecutor(connection).migrate(head)
        new = MigrationExecutor(connection).loader.project_state(head).apps
        current = new.get_model("core", "Request")
        assert current.objects.get(pk=before.pk).resolved_at is None
        Team.objects.create(trigger="testnew", internal_channel_id="CN", created_by="U0")
        after = Request.objects.create(source_root_ts="2.0", **fields)
        Episode.objects.create(request=after, seq=1, kind="initial", started_at=after.created_at)
        assert not current.objects.get(pk=after.pk).resolution_workflow
        MigrationExecutor(connection).migrate(base)
        assert Request.objects.filter(team=team, status="answered", question_text="keep").count() == 2
        MigrationExecutor(connection).migrate(head)
        current.objects.filter(pk=after.pk).update(resolution_workflow=True)
        with pytest.raises(IrreversibleError):
            MigrationExecutor(connection).migrate(base)
        assert current.objects.get(pk=after.pk).resolution_workflow
    finally:
        MigrationExecutor(connection).migrate(head)
