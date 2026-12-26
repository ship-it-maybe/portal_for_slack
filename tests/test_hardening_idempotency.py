"""A single effect under duplicate events (mirror/answer/close/trigger)."""

from unittest.mock import MagicMock

import pytest
from slack_sdk.errors import SlackApiError
from django.utils import timezone

from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK
from bolt.handlers import answer, mirror, trigger_message
from core.models import (
    MirrorEvent,
    ProcessedEvent,
    Request,
    RequestStatus,
    Team,
)
from core.services.idempotency import make_event_key
from core.services.payload import encode_payload

pytestmark = pytest.mark.django_db


def _team(trigger="qa"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )


def _request(team, *, status=RequestStatus.OPEN):
    return Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        question_text="вопрос",
        status=status,
        last_activity_at=timezone.now(),
    )


def _thread_event(text="уточнение", *, ts="100.1"):
    return {
        "channel": "C_SRC",
        "channel_type": "channel",
        "thread_ts": "100.0",
        "ts": ts,
        "user": "U_AUTH",
        "text": text,
    }


def test_mirror_duplicate_delivery_posts_once():
    team = _team()
    _request(team)
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.5"}

    mirror.handle_possible_mirror(_thread_event(), client)
    mirror.handle_possible_mirror(_thread_event(), client)  # same ts

    assert client.chat_postMessage.call_count == 1
    assert MirrorEvent.objects.count() == 1


def _answer_view(req, text="ответ", view_id="V1"):
    return {
        "id": view_id,
        "state": {"values": {ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": text}}}},
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }


def test_answer_duplicate_submit_posts_once():
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_RESP"]}
    client.chat_postMessage.return_value = {"ts": "1"}
    ack = MagicMock()
    body = {"user": {"id": "U_RESP"}}

    answer.handle_answer_submit(ack, body, _answer_view(req), client)
    calls_after_first = client.chat_postMessage.call_count
    answer.handle_answer_submit(ack, body, _answer_view(req), client)  # duplicate

    # The second submit added no new posts.
    assert client.chat_postMessage.call_count == calls_after_first
    req.refresh_from_db()
    assert req.status == RequestStatus.ANSWERED


def test_close_double_click_closes_once():
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_RESP"]}
    ack = MagicMock()
    body = {"user": {"id": "U_RESP"}, "actions": [{"value": str(req.id)}]}

    answer.handle_close_button(ack, body, client)
    calls_after_first = client.chat_postMessage.call_count
    answer.handle_close_button(ack, body, client)  # repeated click

    assert client.chat_postMessage.call_count == calls_after_first
    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED


def test_trigger_duplicate_event_skipped():
    _team(trigger="helpdesk")
    client = MagicMock()
    client.chat_postEphemeral.return_value = {"ok": True}
    event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "ts": "55.5",
        "user": "U_X",
        "text": "!helpdesk помоги",
    }

    assert trigger_message.handle_message(event, client) is True
    first = client.chat_postEphemeral.call_count
    assert trigger_message.handle_message(event, client) is True  # duplicate ts
    assert client.chat_postEphemeral.call_count == first  # repeat didn't send the prompt


def test_trigger_releases_key_when_ephemeral_fails():
    _team(trigger="helpdesk")
    client = MagicMock()
    client.chat_postMessage.side_effect = SlackApiError(
        "err", {"error": "channel_not_found"}
    )
    event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "ts": "77.7",
        "user": "U_X",
        "text": "!helpdesk помоги",
    }

    trigger_message.handle_message(event, client)

    # Compensation: the key is released, a redelivery can show the prompt again.
    key = make_event_key("C_SRC", "77.7", kind="trigger")
    assert not ProcessedEvent.objects.filter(event_key=key).exists()
