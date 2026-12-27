"""One active destination per source thread, even across independent transactions."""

from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.core.management import call_command
from django.db import close_old_connections, connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from django.utils.translation import override

from bolt.handlers import answer, create_request, edits, mirror, trigger_message
from core.models import Request, RequestStatus, Team
from core.services import rate_limit, resolution
from core.services.log_redact import pseudonymize
from core.services.thread_routing import ThreadInUse
from core.services.trigger_parser import ParsedTrigger
from core.settings.logging import JsonFormatter, TextFormatter

pytestmark = pytest.mark.django_db


@pytest.fixture
def teams(monkeypatch):
    monkeypatch.setattr(rate_limit, "_default", rate_limit.RateLimiter())
    return tuple(
        Team.objects.create(
            trigger=name, internal_channel_id=channel, created_by="test",
            language="en", rate_limit_per_user_per_min=limit,
        ) for name, channel, limit in [("alpha", "C01", 5), ("beta", "C02", 1)]
    )


@pytest.fixture
def client_stub(monkeypatch):
    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *args: None)
    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *args: SimpleNamespace(name="A", department=""))
    monkeypatch.setattr(create_request, "sync_internal_card_reactions", MagicMock())
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *args, **kwargs: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", MagicMock())
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.0"}
    return client


def _call(client, team, ts="10.1", root="10.0"):
    event = {"channel": "CS", "thread_ts": root, "ts": ts, "user": "U_SECRET", "text": "!desk private tail"}
    return trigger_message._run_flow(event, ParsedTrigger(team.trigger, "private tail"), client)


def _submit(client, team, channel="CS", root="10.0"):
    payload = {
        "team_id": team.pk, "author": "U1", "channel": channel, "thread_ts": root,
        "invocation_ts": "10.1", "prompt_ts": "10.2", "destination": team.internal_channel_id,
    }
    ack = MagicMock()
    view = {"private_metadata": create_request.encode_payload(payload), "state": {"values": {}}}
    create_request.handle_create_submit(ack, {}, view, client)
    return ack


def _previous(team, **kwargs):
    return Request.objects.create(
        team=team, source_channel_id="CS", source_root_ts="10.0", source_invocation_ts="10.1",
        internal_thread_ts="15.0", status=RequestStatus.CLOSED, closed_at=timezone.now(), **kwargs,
    )


def _race(left, right):
    barrier = Barrier(2)

    def run(action):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            action()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(run, action) for action in (left, right)]
        for job in jobs:
            job.result(timeout=20)


def test_second_team_gets_a_private_next_step_and_cannot_use_a_stale_form(client_stub, teams):
    alpha, beta = teams
    _submit(client_stub, alpha)
    first = Request.objects.get()
    client_stub.reset_mock()
    _call(client_stub, beta)
    call = client_stub.chat_postEphemeral.call_args.kwargs
    assert call["user"] == "U_SECRET" and "new thread" in call["text"]
    assert "alpha" not in call["text"] and f"#{first.pk}" not in call["text"]
    ack = _submit(client_stub, beta)
    assert ack.call_args.kwargs["response_action"] == "errors"
    assert "new thread" in str(ack.call_args.kwargs["errors"])
    assert Request.objects.get() == first
    client_stub.chat_postMessage.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_simultaneous_team_submissions_create_one_card(client_stub, teams):
    _race(*[lambda t=t: _submit(client_stub, t) for t in teams])
    req = Request.objects.get()
    client_stub.chat_postMessage.assert_called_once()
    assert client_stub.chat_postMessage.call_args.kwargs["channel"] == req.internal_channel_id
    assert req.internal_thread_ts == "200.0"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("resolved", [True, False])
@pytest.mark.parametrize("crossed", [False, True])
def test_concurrent_return_and_new_team_never_share_a_thread(teams, client_stub, resolved, crossed):
    alpha, beta = teams
    old = _previous(
        alpha, author_user_id="U1", resolved_at=timezone.now() if resolved else None, resolution_workflow=resolved,
    )

    def reopen():
        if resolved:
            # A new worker thread does not inherit Django's active locale.
            with override(alpha.language):
                try:
                    resolution.reopen(old, "U1")
                except resolution.Conflict as exc:
                    assert isinstance(exc.__cause__, ThreadInUse)
                    assert "new thread" in str(exc)
        else:
            body = {"user": {"id": "U2"}, "actions": [{"value": str(old.pk)}]}
            answer.handle_reopen_button(MagicMock(), body, client_stub)

    route = (old.source_channel_id, old.source_root_ts)
    if crossed:
        route = (old.internal_channel_id, old.internal_thread_ts)
    _race(reopen, lambda: _submit(client_stub, beta, *route))
    winner = Request.objects.get(status="open")
    assert winner.work_period == (2 if winner.pk == old.pk else 1)
    assert Request.objects.filter(pk=old.pk).exists()


@pytest.mark.parametrize("resolved", [True, False])
def test_return_refuses_when_another_team_uses_the_former_card_thread(teams, client_stub, resolved):
    old = _previous(
        teams[0], author_user_id="U1", resolved_at=timezone.now() if resolved else None, resolution_workflow=resolved,
    )
    _submit(client_stub, teams[1], old.internal_channel_id, old.internal_thread_ts)
    assert Request.objects.filter(team=teams[1], status="open").exists()
    if resolved:
        with override(teams[0].language), pytest.raises(resolution.Conflict, match="new thread"):
            resolution.reopen(old, "U1")
    else:
        body = {"user": {"id": "U2"}, "actions": [{"value": str(old.pk)}]}
        answer.handle_reopen_button(MagicMock(), body, client_stub)
        assert "new thread" in client_stub.chat_postEphemeral.call_args.kwargs["text"]
    old.refresh_from_db()
    assert old.status == "closed" and old.work_period == 1
    assert Request.objects.filter(status="open").count() == 1


def test_late_confirmation_cannot_take_over_an_active_thread(teams):
    pending = Request.objects.create(team=teams[0], source_channel_id="CS", source_root_ts="10.0")
    Request.objects.create(team=teams[1], source_channel_id=pending.internal_channel_id, source_root_ts="15.0")
    with pytest.raises(ThreadInUse):
        create_request._persist_internal_thread_ts(pending, "15.0")
    pending.refresh_from_db()
    assert not pending.internal_thread_ts


def test_review_reports_crossed_source_and_card_and_refuses_conflicting_binding(teams):
    from django.core.management.base import CommandError

    first = Request.objects.create(
        team=teams[0], source_channel_id="CS", source_root_ts="10.0", internal_thread_ts="15.0",
    )
    second = Request.objects.create(
        team=teams[1], source_channel_id=first.internal_channel_id, source_root_ts=first.internal_thread_ts,
        internal_thread_ts="25.0",
    )
    output = StringIO()
    call_command("review_request_routes", stdout=output)
    assert f"#{first.pk}" in output.getvalue() and f"#{second.pk}" in output.getvalue()
    Request.objects.filter(pk=first.pk).update(internal_channel_id="")
    with pytest.raises(CommandError):
        call_command(
            "review_request_routes", "--request", str(first.pk), "--confirm-channel", first.internal_channel_id,
        )
    first.refresh_from_db()
    assert not first.internal_channel_id


def test_invalid_deadline_does_not_reopen_or_destroy_the_close_notice(teams, client_stub, monkeypatch):
    old = _previous(teams[0])
    monkeypatch.setattr(answer, "compute_sla_deadline", MagicMock(side_effect=ValueError("invalid")))
    body = {"user": {"id": "U2"}, "actions": [{"value": str(old.pk)}]}
    answer.handle_reopen_button(MagicMock(), body, client_stub)
    old.refresh_from_db()
    assert old.status == "closed" and old.work_period == 1
    client_stub.chat_delete.assert_not_called()
    client_stub.chat_postEphemeral.assert_called_once()


@pytest.mark.parametrize("reason,author", [("withdrawn", "U1"), ("duplicate", "U1"), ("", "")])
def test_cancelled_or_anonymized_request_needs_a_new_thread(teams, client_stub, reason, author):
    _previous(
        teams[0], resolution_workflow=True, cancellation_reason=reason, author_user_id=author,
        resolved_at=None if reason else timezone.now(),
    )
    _call(client_stub, teams[0])
    assert "new thread" in client_stub.chat_postEphemeral.call_args.kwargs["text"]
    client_stub.chat_postMessage.assert_not_called()


def test_limits_and_diagnostics_follow_the_team_and_source_event(teams, client_stub, caplog):
    logger = trigger_message.logger
    logger.addHandler(caplog.handler)
    try:
        _call(client_stub, teams[0], "10.1")
        _call(client_stub, teams[1], "10.2")
        _call(client_stub, teams[1], "10.3")
    finally:
        logger.removeHandler(caplog.handler)
    assert client_stub.chat_postMessage.call_count == 2
    client_stub.chat_postEphemeral.assert_called_once()
    records = [rec for rec in caplog.records if rec.name == logger.name]
    for formatter in (TextFormatter(), JsonFormatter()):
        output = "\n".join(formatter.format(record) for record in records)
        assert "U_SECRET" not in output and "private tail" not in output
        assert output.count(pseudonymize("U_SECRET")) >= 3
        for ts in ("10.1", "10.2", "10.3"):
            assert f"trigger:CS:{ts}" in output


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("crossed", [False, True])
def test_upgrade_stops_before_changing_conflicting_rows(crossed):
    base = [("core", "0061_resolution_workflow")]
    executor = MigrationExecutor(connection)
    head = executor.loader.graph.leaf_nodes()
    executor.migrate(base)
    old = executor.loader.project_state(base).apps
    OldRequest, OldTeam = old.get_model("core", "Request"), old.get_model("core", "Team")
    try:
        for name in ("aa", "bb"):
            team = OldTeam.objects.create(trigger=name, internal_channel_id=f"C{name}", created_by="test")
            OldRequest.objects.create(
                team=team, internal_channel_id=team.internal_channel_id, internal_thread_ts="20.0",
                source_channel_id="Caa" if crossed and name == "bb" else "CS",
                source_root_ts="20.0" if crossed and name == "bb" else "10.0", source_invocation_ts="10.0",
                status="open" if name == "aa" else "answered", author_user_id="U1", question_text="keep",
            )
        with pytest.raises(RuntimeError, match="review_request_routes"):
            MigrationExecutor(connection).migrate(head)
        assert OldRequest.objects.filter(question_text="keep").count() == 2
    finally:
        OldRequest.objects.filter(status="answered").update(status="closed")
        MigrationExecutor(connection).migrate(head)


@pytest.mark.django_db(transaction=True)
def test_ambiguous_legacy_rows_do_not_choose_a_recipient(client_stub, teams):
    constraint = next(c for c in Request._meta.constraints if c.name == "uniq_active_request_per_thread")
    with connection.schema_editor() as editor:
        editor.remove_constraint(Request, constraint)
    try:
        for team in teams:
            Request.objects.create(
                team=team, source_channel_id="CS", source_root_ts="10.0", source_invocation_ts="10.0",
                author_user_id="U1", internal_thread_ts="15.0", question_text="keep",
            )
        message = {"channel": "CS", "thread_ts": "10.0", "ts": "10.1", "user": "U1", "text": "reply"}
        mirror.handle_possible_mirror(message, client_stub)
        edits.handle_message_changed({"channel": "CS", "message": dict(message, ts="10.0")}, client_stub)
        client_stub.chat_postMessage.assert_not_called()
        client_stub.chat_update.assert_not_called()
        assert Request.objects.filter(question_text="keep").count() == 2
    finally:
        Request.objects.filter(team=teams[0]).update(status="closed")
        with connection.schema_editor() as editor:
            editor.add_constraint(Request, constraint)
