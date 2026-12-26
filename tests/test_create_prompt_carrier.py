"""A visible prompt must survive the transition from intake to a request."""

from unittest.mock import MagicMock

import pytest
from slack_sdk.errors import SlackApiError

from bolt.constants import CANCEL_REQUEST_BUTTON, CREATE_REQUEST_BUTTON
from bolt.handlers import create_request, trigger_message
from core.models import ProcessedEvent, Request, Team
from core.services.idempotency import make_event_key
from core.services.payload import encode_payload

pytestmark = pytest.mark.django_db

_PROMPT_TS = "900.5"


def _team(trigger="helpdesk"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id="C_INT", created_by="t"
    )


def _client():
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": _PROMPT_TS}
    return client


def _root_event(text="!helpdesk сломался вход", *, ts="900.1", user="U_AUTHOR"):
    return {
        "channel": "C_SRC",
        "channel_type": "channel",
        "ts": ts,
        "user": user,
        "text": text,
    }


def _reply_event(text="!helpdesk сломался вход", *, ts="900.7", user="U_AUTHOR"):
    return {**_root_event(text, ts=ts, user=user), "thread_ts": "900.1"}


def _button_body(action_id, *, user="U_AUTHOR", payload=None):
    """A `block_actions` payload from a button in an ORDINARY message.

    For a message (unlike an ephemeral) the prompt's coordinates arrive in
    `container` — that is what we edit or delete afterwards.
    """
    return {
        "user": {"id": user},
        "trigger_id": "T1",
        "channel": {"id": "C_SRC"},
        "container": {
            "type": "message",
            "channel_id": "C_SRC",
            "message_ts": _PROMPT_TS,
            "thread_ts": "900.1",
            "is_ephemeral": False,
        },
        "actions": [{"action_id": action_id, "value": encode_payload(payload or {})}],
    }


def _payload(team, **kw):
    base = {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "900.1",
        "invocation_ts": "900.1",
        "author": "U_AUTHOR",
        "tail": "сломался вход",
    }
    base.update(kw)
    return base


def _action_ids(blocks):
    return [
        element["action_id"]
        for block in blocks
        for element in block.get("elements", [])
        if element.get("action_id")
    ]


def test_create_prompt_is_a_real_thread_message_not_an_ephemeral():
    _team()
    client = _client()

    trigger_message.handle_message(_root_event(), client)

    client.chat_postEphemeral.assert_not_called()
    client.chat_postMessage.assert_called_once()
    kwargs = client.chat_postMessage.call_args.kwargs
    assert kwargs["channel"] == "C_SRC"
    # The prompt is a reply inside the invocation's thread, not a standalone
    # channel message: for a top-level call the author's own message is the
    # thread root.
    assert kwargs["thread_ts"] == "900.1"
    assert CREATE_REQUEST_BUTTON in _action_ids(kwargs["blocks"])


def test_create_prompt_in_thread_reply_goes_to_the_thread_root():
    _team()
    client = _client()

    trigger_message.handle_message(_reply_event(), client)

    client.chat_postEphemeral.assert_not_called()
    assert client.chat_postMessage.call_args.kwargs["thread_ts"] == "900.1"


def _patch_create_network(monkeypatch):
    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *a, **k: "")

    class _Prof:
        name = "Иван"
        department = "Логистика"

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())


def test_request_created_edits_the_prompt_instead_of_posting_a_second_message(
    monkeypatch,
):
    _patch_create_network(monkeypatch)
    team = _team()
    view = {
        "state": {"values": {}},
        "private_metadata": encode_payload(_payload(team, prompt_ts=_PROMPT_TS)),
    }
    client = _client()

    create_request.handle_create_submit(MagicMock(), {}, view, client)

    req = Request.objects.get(team=team)

    client.chat_update.assert_called_once()
    update = client.chat_update.call_args.kwargs
    assert update["channel"] == "C_SRC"
    assert update["ts"] == _PROMPT_TS
    assert f"#{req.id}" in update["text"]
    # No buttons are left on the edited message.
    assert _action_ids(update.get("blocks") or []) == []

    # No second message to the author appears in the source channel — neither
    # an ordinary one (the former public ack) nor an ephemeral.
    source_posts = [
        c
        for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    ]
    assert source_posts == []
    client.chat_postEphemeral.assert_not_called()


def test_created_text_drops_the_paired_phrases(monkeypatch):
    """"...and handed to team" pairs with "is with team", and "watch this
    thread" states the obvious now that the message itself lives in the
    thread."""
    _patch_create_network(monkeypatch)
    team = _team()
    view = {
        "state": {"values": {}},
        "private_metadata": encode_payload(_payload(team, prompt_ts=_PROMPT_TS)),
    }
    client = _client()

    create_request.handle_create_submit(MagicMock(), {}, view, client)

    text = client.chat_update.call_args.kwargs["text"]
    assert "редан команде" not in text
    assert "этом треде" not in text
    # The SLA lines stay.
    assert "рабочие часы" in text


def test_cancel_by_the_invoking_author_deletes_the_prompt():
    team = _team()
    body = _button_body(
        CANCEL_REQUEST_BUTTON, user="U_AUTHOR", payload=_payload(team)
    )
    client = _client()

    create_request.handle_cancel_button(MagicMock(), body, client)

    client.chat_delete.assert_called_once()
    kwargs = client.chat_delete.call_args.kwargs
    assert kwargs["channel"] == "C_SRC"
    assert kwargs["ts"] == _PROMPT_TS


def test_cancel_by_a_stranger_leaves_the_prompt_in_place():
    """"Not needed" is limited to the person who called the bot, so an
    outsider cannot clear the prompt out of someone else's thread."""
    team = _team()
    body = _button_body(
        CANCEL_REQUEST_BUTTON, user="U_STRANGER", payload=_payload(team)
    )
    client = _client()

    create_request.handle_cancel_button(MagicMock(), body, client)

    client.chat_delete.assert_not_called()


def test_create_button_is_open_to_any_thread_participant():
    team = _team()
    body = _button_body(
        CREATE_REQUEST_BUTTON, user="U_COLLEAGUE", payload=_payload(team)
    )
    client = _client()

    create_request.handle_create_button(MagicMock(), body, client)

    client.views_open.assert_called_once()


def test_edit_failure_falls_back_to_a_message_in_the_same_thread(monkeypatch):
    """`chat.update` fails only if the prompt is no longer there (someone
    deleted it). The confirmation still has to reach the thread and stay
    there, so the fallback is another ordinary message — not an ephemeral,
    which is the carrier this whole change moved away from.

    This replaces the old stale-`response_url` fallback: `response_url` lived
    ~30 minutes while the signed button token lives a day, and on a stale URL
    Slack silently returned 404. `chat.update` by channel+ts has no expiry.
    """
    _patch_create_network(monkeypatch)
    team = _team()
    view = {
        "state": {"values": {}},
        "private_metadata": encode_payload(_payload(team, prompt_ts=_PROMPT_TS)),
    }
    client = _client()
    client.chat_update.side_effect = SlackApiError(
        message="gone", response={"error": "message_not_found"}
    )

    create_request.handle_create_submit(MagicMock(), {}, view, client)

    req = Request.objects.get(team=team)
    source_posts = [
        c
        for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    ]
    assert len(source_posts) == 1
    assert source_posts[0].kwargs["thread_ts"] == "900.1"
    assert f"#{req.id}" in source_posts[0].kwargs["text"]
    client.chat_postEphemeral.assert_not_called()


def test_prompt_post_failure_releases_the_idempotency_claim():
    """The claim is held only against a result the person actually saw. If the
    prompt never got posted, a Slack redelivery of the same event must get a
    second chance instead of being swallowed as a duplicate."""
    _team()
    client = _client()
    client.chat_postMessage.side_effect = SlackApiError(
        message="nope", response={"error": "channel_not_found"}
    )

    trigger_message.handle_message(_root_event(), client)

    assert not ProcessedEvent.objects.filter(
        event_key=make_event_key("C_SRC", "900.1", kind="trigger")
    ).exists()
