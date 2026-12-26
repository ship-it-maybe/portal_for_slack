"""Stability: the "Answered" status on reply doesn't close the request."""

from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK
from bolt.handlers import answer
from core.models import Request, RequestStatus, Team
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


def _answer_view(req, text="ответ"):
    return {
        "state": {"values": {ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": text}}}},
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }


def test_answer_sets_answered_not_closed():
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_RESP"]}
    ack = MagicMock()
    body = {"user": {"id": "U_RESP"}}

    answer.handle_answer_submit(ack, body, _answer_view(req), client)

    req.refresh_from_db()
    assert req.status == RequestStatus.ANSWERED
    assert req.closed_at is None
    client.chat_update.assert_called_once()


def test_can_answer_twice_when_answered():
    team = _team()
    req = _request(team, status=RequestStatus.ANSWERED)
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_RESP"]}
    ack = MagicMock()
    body = {"user": {"id": "U_RESP"}}

    answer.handle_answer_submit(ack, body, _answer_view(req, "доответ"), client)

    req.refresh_from_db()
    assert req.status == RequestStatus.ANSWERED
    assert client.chat_postMessage.call_count >= 1
