"""Keep existing closing behavior while protecting unanswered questions in new teams."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_old_policy_and_history_and_new_teams_are_protected():
    base = [("core", "0061_resolution_workflow")]
    executor = MigrationExecutor(connection)
    head = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(base)
        old = executor.loader.project_state(base).apps
        OldTeam = old.get_model("core", "Team")
        OldRequest = old.get_model("core", "Request")
        existing = OldTeam.objects.create(trigger="old", internal_channel_id="COLD", created_by="test")
        for index, status in enumerate(["open", "answered", "closed"]):
            OldRequest.objects.create(team=existing, status=status, source_channel_id="CSOURCE",
                                      source_root_ts=f"1.{index}", source_invocation_ts=f"1.{index}",
                                      author_user_id="UAUTHOR", question_text="keep")
        before = list(OldRequest.objects.values().order_by("pk"))
        MigrationExecutor(connection).migrate(head)
        new = MigrationExecutor(connection).loader.project_state(head).apps
        Team = new.get_model("core", "Team")
        assert Team.objects.get(pk=existing.pk).auto_close_unanswered is True
        assert list(OldRequest.objects.values().order_by("pk")) == before
        created = Team.objects.create(trigger="new", internal_channel_id="CNEW", created_by="test")
        assert created.auto_close_unanswered is False
        # The old app's historical model can still insert during a rolling update.
        rolling = OldTeam.objects.create(trigger="rolling", internal_channel_id="CROLLING", created_by="test")
        assert Team.objects.get(pk=rolling.pk).auto_close_unanswered is False
    finally:
        MigrationExecutor(connection).migrate(head)
