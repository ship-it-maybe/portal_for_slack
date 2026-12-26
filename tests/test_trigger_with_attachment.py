"""Accept commands accompanied by an image."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from bolt.constants import CREATE_REQUEST_BUTTON
from bolt.handlers import trigger_message
from core.models import Team
from core.services.trigger_parser import (
    is_mirrorable_message,
    is_processable_message,
)

pytestmark = pytest.mark.django_db


def _team(trigger="helpdesk"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id="C_INT", created_by="t"
    )


def _client():
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "900.5"}
    return client


def _file_share_event(text, *, ts="900.1"):
    """A message posted with attachments, as Slack delivers it."""
    return {
        "channel": "C_SRC",
        "channel_type": "channel",
        "ts": ts,
        "user": "U_AUTHOR",
        "subtype": "file_share",
        "text": text,
        "files": [
            {"id": "F1", "name": "screenshot.png", "mimetype": "image/png"},
            {"id": "F2", "name": "screenshot2.png", "mimetype": "image/png"},
        ],
    }


def test_file_share_with_a_caption_is_processable():
    assert is_processable_message(_file_share_event("!helpdesk сломался вход"))


def test_file_share_without_text_stays_out_of_the_trigger_path():
    """No caption means nothing to parse — the mirror owns that case, and its
    own test pins it. Keep the two paths from disagreeing."""
    event = _file_share_event("")
    assert not is_processable_message(event)
    assert is_mirrorable_message(event)


def test_trigger_with_screenshots_gets_the_create_prompt():
    _team()
    client = _client()

    was_trigger = trigger_message.handle_message(
        _file_share_event("!helpdesk привет! не проходит оплата"), client
    )

    assert was_trigger is True, (
        "returning False sends the message to the mirror instead — that is how "
        "the invocation disappeared without a trace"
    )
    client.chat_postMessage.assert_called_once()
    kwargs = client.chat_postMessage.call_args.kwargs
    assert kwargs["channel"] == "C_SRC"
    assert kwargs["thread_ts"] == "900.1"

    action_ids = [
        element["action_id"]
        for block in kwargs["blocks"]
        for element in block.get("elements", [])
        if element.get("action_id")
    ]
    assert CREATE_REQUEST_BUTTON in action_ids


def test_the_caption_after_the_trigger_becomes_the_question():
    """The text next to the screenshots is the question — it must survive into
    the prompt's payload, not be dropped with the subtype."""
    from core.services.payload import decode_payload

    _team()
    client = _client()

    trigger_message.handle_message(
        _file_share_event("!helpdesk не проходит оплата картой"), client
    )

    blocks = client.chat_postMessage.call_args.kwargs["blocks"]
    token = next(
        element["value"]
        for block in blocks
        for element in block.get("elements", [])
        if element.get("action_id") == CREATE_REQUEST_BUTTON
    )
    assert decode_payload(token)["tail"] == "не проходит оплата картой"


def test_dismissing_the_prompt_is_logged(caplog):
    import logging

    from bolt.constants import CANCEL_REQUEST_BUTTON
    from bolt.handlers import create_request
    from core.services.payload import encode_payload

    team = _team()
    payload = {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "900.1",
        "invocation_ts": "900.1",
        "author": "U_AUTHOR",
        "tail": "вопрос",
    }
    body = {
        "user": {"id": "U_AUTHOR"},
        "actions": [
            {"action_id": CANCEL_REQUEST_BUTTON, "value": encode_payload(payload)}
        ],
        "container": {
            "type": "message",
            "channel_id": "C_SRC",
            "message_ts": "900.5",
            "thread_ts": "900.1",
        },
    }

    app_logger = logging.getLogger("support_comms")
    previous_level = app_logger.level
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    caplog.set_level(logging.INFO)
    try:
        create_request.handle_cancel_button(MagicMock(), body, _client())
    finally:
        app_logger.removeHandler(caplog.handler)
        app_logger.setLevel(previous_level)

    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "create-prompt dismissed by author" in logged
    assert "900.5" in logged, "the ts ties the log line to the message that vanished"
    assert "U_AUTHOR" not in logged, "the raw Slack ID stays out of routine logs"
