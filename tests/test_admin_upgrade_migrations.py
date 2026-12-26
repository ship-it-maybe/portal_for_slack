"""Exercise the admin release against an existing PostgreSQL schema and data."""

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor


def _core_rows(tables):
    with connection.cursor() as cursor:
        result = {}
        for table in tables:
            cursor.execute(f"SELECT * FROM {connection.ops.quote_name(table)}")
            result[table] = sorted(cursor.fetchall(), key=repr)
        return result


@pytest.mark.django_db(transaction=True)
def test_admin_upgrade_preserves_existing_history_and_access():
    """0059 adds group grants; 0060 changes labels only. A production upgrade
    must preserve old settings, individual access, open/closed requests and
    their work periods, including when old app processes still read the DB.
    Reversing the copy-only migration must also retain newly assigned grants.
    """
    previous = ("core", "0058_request_closed_notice_channel_id_and_more")
    groups = ("core", "0059_teamgroupmembership")
    current = ("core", "0060_admin_usability_copy")
    executor = MigrationExecutor(connection)
    head = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([previous])
        old = executor.loader.project_state([previous]).apps
        team = old.get_model("core", "Team").objects.create(
            trigger="upgrade", internal_channel_id="C_UPGRADE", created_by="test",
            sla_normal_hours=7,
        )
        user = old.get_model("auth", "User").objects.create(username="upgrade", is_staff=True)
        group = old.get_model("auth", "Group").objects.create(name="Upgrade operators")
        user.groups.add(group)
        old.get_model("core", "TeamMembership").objects.create(user=user, team=team)
        Request = old.get_model("core", "Request")
        for index, status in enumerate(("open", "closed")):
            request = Request.objects.create(
                team=team, status=status, source_channel_id="C_SOURCE",
                source_root_ts=f"100.{index}", source_invocation_ts=f"100.{index}",
                author_user_id="U_AUTHOR", question_text="Existing history",
            )
            old.get_model("core", "RequestEpisode").objects.create(
                request=request, seq=1, kind="initial", started_at=request.created_at,
            )
        tables = sorted(t for t in connection.introspection.table_names() if t.startswith("core_"))
        before = _core_rows(tables)

        executor = MigrationExecutor(connection)
        executor.migrate([current])
        assert _core_rows(tables) == before
        assert Request.objects.filter(team=team).count() == 2  # Old model remains usable.
        new = executor.loader.project_state([current]).apps
        Grant = new.get_model("core", "TeamGroupMembership")
        assert Grant.objects.count() == 0  # Upgrade itself must not widen access.
        grant = Grant.objects.create(team_id=team.pk, group_id=group.pk)
        with pytest.raises(IntegrityError), transaction.atomic():
            Grant.objects.create(team_id=team.pk, group_id=group.pk)

        executor = MigrationExecutor(connection)
        executor.migrate([groups])
        assert _core_rows(tables) == before
        assert Grant.objects.filter(pk=grant.pk).exists()
        executor = MigrationExecutor(connection)
        executor.migrate([current])
        executor = MigrationExecutor(connection)
        assert executor.migration_plan([current]) == []
        assert _core_rows(tables) == before
        assert Grant.objects.filter(pk=grant.pk).exists()
    finally:
        MigrationExecutor(connection).migrate(head)
