"""Answering a request records Request analytics fields:
answered_by_user_id (who answered) and first_response_seconds (reaction time),
and also updates last_activity_at."""

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK
from bolt.handlers.answer import handle_answer_submit
from core.models import Request, RequestStatus, Team
from core.services.payload import encode_payload

pytestmark = pytest.mark.django_db


def _team():
    return Team.objects.create(
        trigger="an", internal_channel_id="C_AN", created_by="t"
    )


def _request(team):
    return Request.objects.create(
        team=team,
        source_channel_id="C1",
        source_root_ts="1.1",
        source_invocation_ts="1.1",
        author_user_id="U_AUTHOR",
        question_text="вопрос",
        status=RequestStatus.OPEN,
    )


def _view(req, text="ответ команды"):
    return {
        "state": {"values": {ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": text}}}},
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }


def test_answer_populates_responder_and_first_response(monkeypatch):
    team = _team()
    req = _request(team)

    # Shift created_at back 120s so the reaction time is meaningful.
    created = timezone.now() - timedelta(seconds=120)
    Request.objects.filter(pk=req.pk).update(created_at=created, last_activity_at=created)

    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_RESPONDER"]}
    ack = MagicMock()
    body = {"user": {"id": "U_RESPONDER"}}

    handle_answer_submit(ack, body, _view(req), client)

    req.refresh_from_db()
    assert req.status == RequestStatus.ANSWERED
    assert req.closed_at is None
    assert req.answered_by_user_id == "U_RESPONDER"
    assert req.answered_at is not None
    assert req.first_response_seconds is not None
    assert req.first_response_seconds >= 110  # ~120s, with tolerance
    # last_activity_at updated to the moment of the answer (later than original activity).
    assert req.last_activity_at is not None
    assert req.last_activity_at > created
