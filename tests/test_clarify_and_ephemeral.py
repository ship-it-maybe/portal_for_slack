"""Clarify request to the author, internal→source mirror disabled, ephemeral update."""

from unittest.mock import MagicMock, patch

import pytest

from bolt.blocks import internal_post
from bolt.constants import CLARIFY_TEXT_ACTION, CLARIFY_TEXT_BLOCK
from bolt.handlers import answer, create_request, mirror
from core.models import MirrorDirection, MirrorEvent, Request, RequestStatus, Team
from core.services.payload import encode_payload
from core.slack_deeplinks import user_link

pytestmark = pytest.mark.django_db


def _team(trigger="qa"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )


def _request(team, *, internal="200.0", root="100.0"):
    return Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts=root,
        source_invocation_ts=root,
        internal_thread_ts=internal,
        author_user_id="U_AUTH",
        question_text="вопрос",
        status=RequestStatus.OPEN,
    )


def _thread_event(*, channel, thread_ts, ts, text="коммент", user="U1"):
    return {
        "channel": channel,
        "channel_type": "channel",
        "thread_ts": thread_ts,
        "ts": ts,
        "user": user,
        "text": text,
    }


def test_internal_thread_chat_not_mirrored_to_source():
    team = _team()
    req = _request(team)
    client = MagicMock()

    mirror.handle_possible_mirror(
        _thread_event(
            channel=team.internal_channel_id,
            thread_ts=req.internal_thread_ts,
            ts="200.1",
            user="U_RESP",
            text="обсуждаем внутри",
        ),
        client,
    )

    client.chat_postMessage.assert_not_called()
    assert MirrorEvent.objects.filter(direction=MirrorDirection.INTERNAL_TO_SOURCE).count() == 0


def test_clarify_posts_to_source_and_stays_open(monkeypatch):
    team = _team()
    req = _request(team)
    req.author_name = "Автор Тест"
    req.save(update_fields=["author_name"])
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Респондер Тест", department=""),
    )

    view = {
        "id": "V_CL",
        "state": {
            "values": {
                CLARIFY_TEXT_BLOCK: {CLARIFY_TEXT_ACTION: {"value": "пришлите лог"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    body = {"user": {"id": "U_RESP"}}
    answer.handle_clarify_submit(MagicMock(), body, view, client)

    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN
    src_calls = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    ]
    assert len(src_calls) == 1
    src_text = src_calls[0].kwargs["text"]
    assert "пришлите лог" in src_text
    assert "<@U_AUTH>" not in src_text
    assert "<@U_RESP>" not in src_text
    assert user_link("U_RESP") in src_text
    assert "Респондер Тест" in src_text
    assert "уточнение" not in src_text.lower()
    int_calls = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == team.internal_channel_id
        and c.kwargs.get("thread_ts") == req.internal_thread_ts
    ]
    assert len(int_calls) == 1
    int_text = int_calls[0].kwargs["text"]
    assert "пришлите лог" in int_text
    assert "<@U_RESP>" not in int_text
    assert user_link("U_RESP") in int_text
    assert "Респондер Тест" in int_text
    req.refresh_from_db()
    assert req.last_clarify_at is not None


def test_clarify_submit_duplicate_is_deduped(monkeypatch):
    """Redelivery of the same clarify submission (same view.id) does NOT
    duplicate the clarify request in the source thread. Claim happens via
    `mark_processed` BEFORE the post. Unlike the happy-path test, we do NOT
    mock `mark_processed` here — this checks real dedup (simulating a Slack
    view_submission retry)."""
    team = _team()
    req = _request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Респондер", department=""),
    )

    view = {
        "id": "V_DUP",
        "state": {
            "values": {
                CLARIFY_TEXT_BLOCK: {CLARIFY_TEXT_ACTION: {"value": "пришлите лог"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    body = {"user": {"id": "U_RESP"}}

    # Same submission twice (Slack retries view_submission when ack isn't received in time).
    answer.handle_clarify_submit(MagicMock(), body, view, client)
    answer.handle_clarify_submit(MagicMock(), body, view, client)

    src_calls = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    ]
    # Clarify request went out exactly once — the duplicate was cut off by the claim (mark_processed).
    assert len(src_calls) == 1


def test_answer_posts_copy_to_internal_thread(monkeypatch):
    from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK

    team = _team()
    req = _request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Респондер Тест", department=""),
    )

    view = {
        "id": "V_ANS",
        "state": {
            "values": {
                ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "готово, проверьте"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_answer_submit(MagicMock(), {"user": {"id": "U_RESP"}}, view, client)

    int_calls = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == team.internal_channel_id
        and c.kwargs.get("thread_ts") == req.internal_thread_ts
    ]
    assert len(int_calls) == 1
    int_text = int_calls[0].kwargs["text"]
    assert "готово, проверьте" in int_text
    assert "<@U_RESP>" not in int_text
    assert user_link("U_RESP") in int_text
    assert "Респондер Тест" in int_text
    assert "Отправлено" not in int_text


def test_answer_source_post_uses_profile_link_not_mention(monkeypatch):
    from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK

    team = _team()
    req = _request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Респондер Тест", department=""),
    )

    view = {
        "id": "V_ANS_SRC",
        "state": {
            "values": {
                ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "ответ клиенту"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_answer_submit(MagicMock(), {"user": {"id": "U_RESP"}}, view, client)

    src_calls = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    ]
    assert len(src_calls) == 1
    src_text = src_calls[0].kwargs["text"]
    assert "<@U_RESP>" not in src_text
    assert user_link("U_RESP") in src_text
    assert "Респондер Тест" in src_text


def test_close_internal_uses_profile_link_not_mention(monkeypatch):
    team = _team()
    req = _request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Test User", department=""),
    )

    body = {
        "user": {"id": "U_CLOSER"},
        "actions": [{"value": str(req.id)}],
    }
    answer.handle_close_button(MagicMock(), body, client)

    source_calls = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
        and c.kwargs.get("thread_ts") == req.source_root_ts
    ]
    assert len(source_calls) == 1
    close_text = source_calls[0].kwargs["text"]
    assert "<@U_CLOSER>" not in close_text
    assert "Test User" in close_text
    assert user_link("U_CLOSER") in close_text
    assert "если у тебя важное уточнение" in close_text
    assert "/archives/" not in close_text
    assert ":lock:" in close_text
    assert "закрыт" in close_text

    internal_clarify_calls = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == team.internal_channel_id
        and c.kwargs.get("thread_ts") == req.internal_thread_ts
        and "если у тебя важное уточнение" in c.kwargs.get("text", "")
    ]
    assert internal_clarify_calls == []


def test_internal_card_has_clarify_button():
    team = _team()
    req = _request(team)
    blocks = internal_post.build(req)
    action_ids = [
        el["action_id"]
        for b in blocks
        if b.get("type") == "actions"
        for el in b.get("elements", [])
    ]
    assert "clarify_request_btn" in action_ids


@patch("bolt.handlers.create_request.fetch_author_profile")
def test_create_turns_the_prompt_into_the_request_status(mock_profile):
    from core.services.slack_profile import SlackAuthorProfile

    mock_profile.return_value = SlackAuthorProfile(name="", department="")
    team = _team()
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "300.0", "ok": True}

    payload = {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "100.0",
        "invocation_ts": "100.0",
        "author": "U_AUTH",
        "tail": "тест",
        "prompt_ts": "100.5",
    }
    create_request._process_create(
        client, team, payload, None, "normal", "тест вопрос"
    )

    client.chat_update.assert_called_once()
    kwargs = client.chat_update.call_args.kwargs
    assert kwargs["channel"] == "C_SRC"
    assert kwargs["ts"] == "100.5"
    assert "Запрос #" in kwargs["text"]
    assert kwargs["blocks"] is not None
