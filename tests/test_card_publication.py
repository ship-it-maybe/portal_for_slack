"""Submission, replay and channel changes through the real Slack entry points."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone
from slack_sdk.errors import SlackApiError

from bolt.handlers import answer, create_request, mirror, trigger_message
from core.models import Request, RequestEpisode, Team
from core.services.trigger_parser import ParsedTrigger

pytestmark = pytest.mark.django_db


@pytest.fixture
def team():
    return Team.objects.create(
        trigger="desk", internal_channel_id="C1234567890", created_by="test", language="en",
    )


@pytest.fixture
def slack(monkeypatch):
    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *args: None)
    monkeypatch.setattr(
        create_request, "fetch_author_profile", lambda *args: SimpleNamespace(name="Sam", department=""),
    )
    monkeypatch.setattr(create_request, "sync_internal_card_reactions", MagicMock())
    monkeypatch.setattr(create_request, "notify_delivery_failure", MagicMock())
    client = MagicMock()
    client.chat_postMessage.return_value = {"ok": True, "ts": "300.1"}
    client.conversations_members.return_value = {"members": ["U1"]}
    client.auth_test.return_value = {"bot_id": "B1", "user_id": "UBOT"}
    return client


def _submit(team, client, *, channel="C_SOURCE", root="100.0", destination=None):
    payload = {
        "team_id": team.id, "destination": destination or team.internal_channel_id,
        "channel": channel, "thread_ts": root, "invocation_ts": root,
        "author": "U1", "prompt_ts": "101.1", "tail": "Question",
    }
    view = {"private_metadata": create_request.encode_payload(payload), "state": {"values": {}}}
    ack = MagicMock()
    create_request.handle_create_submit(ack, {}, view, client)
    return ack


@pytest.mark.parametrize("delay", [119, 120, 121])
@pytest.mark.parametrize("error", [
    TimeoutError(), {"ok": True}, {"ok": True, "ts": "unknown"},
    {"ok": True, "ts": "300.1", "channel": "COTHER"}, SlackApiError("ambiguous", {"error": "internal_error"}),
])
def test_unknown_result_never_expires_into_a_second_card(slack, team, delay, error):
    slack.chat_postMessage.side_effect = [error, {"ok": True, "ts": "300.2"}]  # A second call would succeed.
    _submit(team, slack)
    req = Request.objects.get()
    assert req.internal_thread_ts == ""
    assert req.internal_channel_id == team.internal_channel_id
    assert create_request.notify_delivery_failure.called
    assert slack.chat_postEphemeral.called

    Request.objects.filter(pk=req.pk).update(created_at=timezone.now() - timedelta(seconds=delay))
    ack = _submit(team, slack)
    assert ack.call_args.kwargs["response_action"] == "errors"
    assert Request.objects.get().pk == req.pk
    assert slack.chat_postMessage.call_count == 1
    assert RequestEpisode.objects.filter(request=req, seq=1).count() == 1


def test_rejected_submission_can_be_corrected_and_retried(team, slack):
    slack.chat_postMessage.side_effect = [
        SlackApiError("rejected", {"error": "channel_not_found"}), {"ok": True, "ts": "300.1"},
    ]
    _submit(team, slack)
    assert not Request.objects.exists()
    _submit(team, slack)
    assert Request.objects.get().internal_thread_ts == "300.1"
    assert RequestEpisode.objects.count() == 1


@pytest.mark.parametrize("problem", [
    "none", "other_bot", "duplicate", "incomplete", "unavailable", "wrong_channel", "read_error",
])
def test_repeat_checks_the_original_card_without_reposting(slack, team, problem):
    slack.chat_postMessage.side_effect = [TimeoutError()]
    _submit(team, slack)
    req = Request.objects.get()
    metadata = slack.chat_postMessage.call_args.kwargs["metadata"]
    card = {"ts": "300.1", "bot_id": "B1", "metadata": metadata}
    matches = [card]
    if problem == "other_bot":
        card["bot_id"] = "B2"
    if problem == "duplicate":
        matches.append(dict(card, ts="300.2"))
    if problem == "unavailable":
        slack.conversations_history.side_effect = TimeoutError()
    if problem == "wrong_channel":
        matches.clear()
    slack.conversations_history.return_value = {
        "ok": problem != "read_error", "messages": matches, "has_more": problem == "incomplete",
    }
    Team.objects.filter(pk=team.pk).update(internal_channel_id="C2222222222")
    event = {"ts": "102.1", "thread_ts": "100.0", "channel": "C_SOURCE", "user": "U1"}
    trigger_message._serve_trigger(event, ParsedTrigger(team.trigger, ""), slack, "retry-original")
    assert slack.conversations_history.call_args.kwargs["channel"] == "C1234567890"
    assert slack.chat_postMessage.call_count == 1
    req.refresh_from_db()
    assert req.internal_thread_ts == ("300.1" if problem == "none" else "")
    assert RequestEpisode.objects.filter(request=req).count() == 1
    assert slack.chat_update.call_count == int(problem == "none")


def test_missing_receipt_cannot_forward_followups_as_top_level_posts(slack, team):
    slack.chat_postMessage.side_effect = [TimeoutError()]
    _submit(team, slack)
    mirror.handle_possible_mirror(
        {"channel": "C_SOURCE", "thread_ts": "100.0", "ts": "103.1", "user": "U1", "text": "More"}, slack,
    )
    assert slack.chat_postMessage.call_count == 1
    from core.models import MirrorEvent

    assert not MirrorEvent.objects.exists()


def test_channel_change_keeps_original_membership_and_delivery_address(slack, team):
    original = team.internal_channel_id
    _submit(team, slack)
    req = Request.objects.get()
    team.internal_channel_id = "C2222222222"
    team.full_clean()
    team.save()
    req.refresh_from_db()
    assert req.team_channel_id == original
    body = {"user": {"id": "U1"}, "actions": [{"value": str(req.pk)}]}
    answer.handle_mark_answered_button(MagicMock(), body, slack)
    assert slack.conversations_members.call_args.kwargs["channel"] == original
    assert slack.chat_update.call_args.kwargs["channel"] == original
    _submit(team, slack, root="104.1")
    assert Request.objects.get(source_root_ts="104.1").team_channel_id == team.internal_channel_id


def test_channel_change_while_resolving_profile_blocks_publication(slack, team, monkeypatch):
    def changed(*args, **kwargs):
        Team.objects.filter(pk=team.pk).update(internal_channel_id="C2222222222")
        return timezone.now() + timedelta(hours=4)

    monkeypatch.setattr(create_request, "compute_sla_deadline", changed)
    _submit(team, slack)
    assert not Request.objects.exists()
    slack.chat_postMessage.assert_not_called()
    assert slack.chat_postEphemeral.called


def test_unknown_legacy_destination_must_be_verified_before_channel_change(slack, team):
    _submit(team, slack)
    Request.objects.update(internal_channel_id="")
    team.internal_channel_id = "C2222222222"
    with pytest.raises(ValidationError, match="channel"):
        team.full_clean()


def test_deadline_calculation_failure_never_confirms_an_unscheduled_request(slack, team, monkeypatch):
    monkeypatch.setattr(create_request, "compute_sla_deadline", MagicMock(side_effect=ValueError("window")))
    _submit(team, slack)
    slack.chat_postMessage.assert_not_called()
    assert slack.chat_postEphemeral.called
    assert not Request.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_confirmation_and_replay_finalize_once(slack, team):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import close_old_connections, connections

    from bolt.handlers import resolution_intake

    slack.chat_postMessage.side_effect = TimeoutError()
    _submit(team, slack)
    req = Request.objects.get()
    barrier = Barrier(2)

    def read_card(**kwargs):
        barrier.wait(timeout=5)
        return {"messages": [{"ts": "300.1", "bot_id": "B1", "metadata": resolution_intake.delivery_metadata(req)}]}

    def check():
        close_old_connections()
        try:
            return resolution_intake.reconcile(slack, Request.objects.get(pk=req.pk))
        finally:
            connections.close_all()

    slack.conversations_history.side_effect = read_card
    with ThreadPoolExecutor(max_workers=2) as pool:
        checks = [pool.submit(check) for _ in range(2)]
        assert [job.result(timeout=10) for job in checks] == [True, True]
    assert slack.chat_postMessage.call_count == 1
    assert slack.chat_update.call_count == 1
    assert RequestEpisode.objects.filter(request=req).count() == 1
    assert Request.objects.get().internal_thread_ts == "300.1"


def test_operator_can_bind_a_verified_legacy_channel_but_never_move_a_card(slack, team):
    from io import StringIO

    from django.core.management import call_command
    from django.core.management.base import CommandError

    from core.services.slack_permalink import internal_thread_permalink

    _submit(team, slack)
    Request.objects.update(internal_channel_id="")
    req = Request.objects.get()
    assert internal_thread_permalink(req) == ""
    output = StringIO()
    call_command("review_request_routes", stdout=output)
    assert f"#{req.pk}" in output.getvalue()
    assert req.question_text not in output.getvalue()
    assert Request.objects.get().internal_channel_id == ""

    def bind(channel):
        call_command("review_request_routes", "--request", str(req.pk), "--confirm-channel", channel)

    with pytest.raises(CommandError):
        bind("not-a-channel")
    bind("C1111111111")
    with pytest.raises(CommandError):
        bind(team.internal_channel_id)
    req.refresh_from_db()
    assert req.team_channel_id == "C1111111111"
    assert "C1111111111" in internal_thread_permalink(req)
    team.internal_channel_id = "C2222222222"
    team.full_clean()
    assert slack.chat_postMessage.call_count == 1
