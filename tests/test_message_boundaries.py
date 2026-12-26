"""Exercise edits, deletion, access control and malformed input."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from freezegun import freeze_time
from django.utils import timezone
from slack_sdk.errors import SlackApiError

from bolt.blocks import ephemeral, internal_post
from bolt.constants import (
    ANSWER_TEXT_ACTION,
    ANSWER_TEXT_BLOCK,
    CREATE_REQUEST_BUTTON,
)
from bolt.handlers import answer, edits, mirror, trigger_message
from core import tasks
from core.models import MirrorDirection, MirrorEvent, Request, RequestStatus, Team
from core.services.payload import decode_payload, encode_payload
from core.services.settings_resolver import bump_version as bump_settings
from core.services.trigger_parser import is_processable_message, parse_trigger_any


def _team(trigger="qa"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )


def _request(team, *, status=RequestStatus.OPEN, question="вопрос"):
    return Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        question_text=question,
        status=status,
        last_activity_at=timezone.now(),
    )


def _thread_event(text="уточнение", *, channel="C_SRC", thread_ts="100.0", ts="100.1",
                  user="U_AUTH", **extra):
    ev = {
        "channel": channel,
        "channel_type": "channel",
        "thread_ts": thread_ts,
        "ts": ts,
        "user": user,
        "text": text,
    }
    ev.update(extra)
    return ev


def _answer_view(req, *, text="ответ", view_id="V1", private_metadata=None):
    return {
        "id": view_id,
        "state": {"values": {ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": text}}}},
        "private_metadata": private_metadata
        if private_metadata is not None
        else encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }


def _client(post_ts="200.5"):
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": post_ts}
    client.conversations_members.return_value = {"members": ["U_RESP"]}
    return client


@pytest.mark.django_db
def test_edit_introduces_trigger_shows_prompt():
    """An edit introducing a trigger shows one deduplicated creation prompt."""
    bump_settings()
    _team(trigger="qa")
    client = _client()

    edit_event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "subtype": "message_changed",
        "ts": "100.2",
        "message": {"text": "!qa теперь с триггером", "user": "U_X", "ts": "100.1"},
        "previous_message": {"text": "обычный текст без триггера", "ts": "100.1"},
    }

    edits.handle_message_changed(edit_event, client)
    # The prompt message in the thread carries the request-creation action.
    assert client.chat_postMessage.call_count == 1
    blocks = client.chat_postMessage.call_args.kwargs["blocks"]
    assert blocks[1]["elements"][0]["action_id"] == CREATE_REQUEST_BUTTON

    # Repeating the same edit does not create a second prompt.
    edits.handle_message_changed(edit_event, client)
    assert client.chat_postMessage.call_count == 1


@pytest.mark.django_db
def test_edit_without_trigger_change_ignored():
    """Ignore an ordinary edit that introduces no trigger or mirror update."""
    bump_settings()
    _team(trigger="qa")
    client = _client()

    edit_event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "subtype": "message_changed",
        "ts": "100.2",
        "message": {"text": "просто поправил опечатку", "user": "U_X", "ts": "100.1"},
        "previous_message": {"text": "просто паправил опечатку", "ts": "100.1"},
    }
    edits.handle_message_changed(edit_event, client)
    assert Request.objects.count() == 0
    client.chat_postEphemeral.assert_not_called()
    client.chat_postMessage.assert_not_called()
    client.chat_update.assert_not_called()


@pytest.mark.django_db
def test_edit_of_mirrored_message_updates_copy():
    """Update an existing mirrored copy in place without creating a new post."""
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.1",
        dst_ts="200.5",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
    )
    client = _client()

    edit_event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "subtype": "message_changed",
        "ts": "100.2",
        "message": {"text": "исправленный текст", "user": "U_AUTH", "ts": "100.1"},
        "previous_message": {"text": "старый текст", "ts": "100.1"},
    }
    edits.handle_message_changed(edit_event, client)

    client.chat_update.assert_called_once()
    kwargs = client.chat_update.call_args.kwargs
    assert kwargs["channel"] == team.internal_channel_id
    assert kwargs["ts"] == "200.5"
    assert "исправленный текст" in kwargs["text"]
    client.chat_postMessage.assert_not_called()


@pytest.mark.django_db
def test_edit_of_invocation_root_updates_card_not_mirror():
    """Editing the invocation updates request text and its existing card."""
    team = _team()
    req = _request(team)
    req.source_invocation_ts = "100.0"
    req.source_root_ts = "100.0"
    req.internal_thread_ts = "200.1"
    req.save(
        update_fields=["source_invocation_ts", "source_root_ts", "internal_thread_ts"]
    )
    client = _client()

    edit_event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "subtype": "message_changed",
        "ts": "100.2",
        "message": {
            "text": "!qa вопрос с дополнением",
            "user": "U_AUTH",
            "ts": "100.0",
            "thread_ts": "100.0",
        },
        "previous_message": {"text": "!qa вопрос", "ts": "100.0"},
    }

    with patch("bolt.handlers.edits.mirror_message_to_internal") as mirror_to_internal:
        edits.handle_message_changed(edit_event, client)

    mirror_to_internal.assert_not_called()
    req.refresh_from_db()
    assert req.question_text == "вопрос с дополнением"
    client.chat_update.assert_called_once()
    kwargs = client.chat_update.call_args.kwargs
    assert kwargs["channel"] == team.internal_channel_id
    assert kwargs["ts"] == "200.1"
    assert kwargs["blocks"] is not None
    body_block = kwargs["blocks"][2]["text"]["text"]
    assert "дополнением" in body_block
    client.chat_postMessage.assert_not_called()
    client.chat_postEphemeral.assert_not_called()


@pytest.mark.django_db
def test_edit_of_unmirrored_reply_lazy_mirrors():
    """Lazily mirror an edited reply that has no prior mirror record."""
    team = _team()
    req = _request(team)
    req.source_invocation_ts = "100.0"
    req.source_root_ts = "100.0"
    req.internal_thread_ts = "200.1"
    req.save(
        update_fields=["source_invocation_ts", "source_root_ts", "internal_thread_ts"]
    )
    client = _client()

    edit_event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "subtype": "message_changed",
        "ts": "100.3",
        "message": {
            "text": "дополнение к треду",
            "user": "U_AUTH",
            "ts": "100.2",
            "thread_ts": "100.0",
        },
        "previous_message": {"text": "дополнение", "ts": "100.2"},
    }

    with patch("bolt.handlers.edits.mirror_message_to_internal") as mirror_to_internal:
        edits.handle_message_changed(edit_event, client)

    mirror_to_internal.assert_called_once()
    called_req, called_event, _called_client = mirror_to_internal.call_args.args
    assert called_req.id == req.id
    assert called_event["ts"] == "100.2"
    assert "дополнение к треду" in called_event["text"]
    client.chat_update.assert_not_called()


@pytest.mark.django_db
def test_delete_mirrored_message_removes_copy_and_row():
    """Delete the mirrored copy and its mirror record together."""
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.1",
        dst_ts="200.5",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
    )
    client = MagicMock()

    deleted_event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "subtype": "message_deleted",
        "ts": "100.3",
        "deleted_ts": "100.1",
    }
    edits.handle_message_deleted(deleted_event, client)

    client.chat_delete.assert_called_once_with(
        channel=team.internal_channel_id, ts="200.5"
    )
    assert MirrorEvent.objects.filter(request=req).count() == 0


@pytest.mark.django_db
def test_p1b_delete_removes_file_copies_from_internal():
    """Deleting a mirrored message also removes every copied attachment message."""
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.1",
        dst_ts="200.5",
        file_dst_ts=["200.6", "200.7"],
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
    )
    client = MagicMock()

    deleted_event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "subtype": "message_deleted",
        "ts": "100.3",
        "deleted_ts": "100.1",
    }
    edits.handle_message_deleted(deleted_event, client)

    deleted_ts = {
        c.kwargs["ts"] for c in client.chat_delete.call_args_list
    }
    # Delete the text copy and both attachment-copy messages.
    assert deleted_ts == {"200.5", "200.6", "200.7"}
    assert all(
        c.kwargs["channel"] == team.internal_channel_id
        for c in client.chat_delete.call_args_list
    )
    assert MirrorEvent.objects.filter(request=req).count() == 0


@pytest.mark.django_db
def test_p1b_delete_file_copy_error_is_best_effort():
    """One attachment deletion failure must not block remaining cleanup."""
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.1",
        dst_ts="",
        file_dst_ts=["200.6", "200.7"],
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
    )
    client = MagicMock()
    client.chat_delete.side_effect = [
        SlackApiError("err", {"error": "message_not_found"}),
        {"ok": True},
    ]

    deleted_event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "subtype": "message_deleted",
        "ts": "100.3",
        "deleted_ts": "100.1",
    }
    edits.handle_message_deleted(deleted_event, client)

    assert client.chat_delete.call_count == 2  # both deletions were attempted
    assert MirrorEvent.objects.filter(request=req).count() == 0  # mirror record was removed


@pytest.mark.django_db
def test_delete_root_posts_internal_notice_keeps_open():
    """Mark a deleted active root internally without automatically closing it."""
    team = _team()
    req = _request(team)
    client = MagicMock()

    deleted_event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "subtype": "message_deleted",
        "ts": "100.3",
        "deleted_ts": "100.0",  # == source_root_ts/source_invocation_ts
    }
    edits.handle_message_deleted(deleted_event, client)

    client.chat_postMessage.assert_called_once()
    kwargs = client.chat_postMessage.call_args.kwargs
    assert kwargs["channel"] == team.internal_channel_id
    assert kwargs["thread_ts"] == req.internal_thread_ts
    assert "удалено" in kwargs["text"].lower()

    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN  # request remains open


@pytest.mark.django_db
def test_no_partial_answered_when_post_fails():
    """Record ANSWERED only after the source post succeeds."""
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_RESP"]}
    client.chat_postMessage.side_effect = SlackApiError(
        "not_in_channel", {"error": "not_in_channel"}
    )
    ack = MagicMock()
    body = {"user": {"id": "U_RESP"}}

    answer.handle_answer_submit(ack, body, _answer_view(req), client)

    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN  # no partial answered state


@pytest.mark.django_db
def test_ownership_enforced_on_answer_and_close():
    """A non-member of the internal channel can neither answer nor close."""
    team = _team()
    req = _request(team)
    client = MagicMock()
    # The outsider is absent from the channel membership response.
    client.conversations_members.return_value = {"members": ["U_INSIDER"]}
    ack = MagicMock()

    # An outsider answer is not published and state is unchanged.
    answer.handle_answer_submit(
        ack, {"user": {"id": "U_OUTSIDER"}}, _answer_view(req), client
    )
    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN
    # Only an ephemeral denial is sent, never a source-channel post.
    assert all(
        c.kwargs.get("channel") != "C_SRC"
        for c in client.chat_postMessage.call_args_list
    )

    # An outsider cannot close the request.
    answer.handle_close_button(
        ack, {"user": {"id": "U_OUTSIDER"}, "actions": [{"value": str(req.id)}]}, client
    )
    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN


@pytest.mark.django_db
def test_file_only_ignored_for_trigger_mirrored_for_source_thread():
    """A file-only message is not a trigger but remains mirrorable."""
    from core.services.trigger_parser import is_mirrorable_message

    team = _team()
    req = _request(team)

    file_only = {
        "channel": "C_SRC", "channel_type": "channel",
        "thread_ts": "100.0", "ts": "100.4", "user": "U_AUTH",
        "subtype": "file_share",
        "files": [{"id": "F1", "name": "screenshot.png"}],
    }
    assert is_processable_message(file_only) is False
    assert is_mirrorable_message(file_only) is True

    client = _client()
    client.files_info.return_value = {
        "file": {
            "id": "F1",
            "name": "screenshot.png",
            "url_private_download": "https://files.slack.com/private/F1",
        }
    }
    client.files_upload_v2.return_value = {"files": [{"id": "F1_UP"}]}
    client.token = "xoxb-test"

    with patch("core.services.mirror_files._download_slack_file", return_value=b"png"):
        mirror.handle_possible_mirror(file_only, client)

    client.chat_postMessage.assert_called_once()
    assert "вложение" in client.chat_postMessage.call_args.kwargs["text"]
    client.files_upload_v2.assert_called_once()
    assert MirrorEvent.objects.filter(request=req).count() == 1

    # Emoji-only content has text and is mirrored normally.
    emoji_only = _thread_event(text=":tada:", ts="100.5")
    assert is_processable_message(emoji_only) is True
    c2 = _client()
    mirror.handle_possible_mirror(emoji_only, c2)
    assert c2.chat_postMessage.call_count == 1
    assert ":tada:" in c2.chat_postMessage.call_args.kwargs["text"]
    assert MirrorEvent.objects.filter(request=req).count() == 2


@pytest.mark.parametrize(
    "lead,label",
    [
        ("\u200b", "ZWSP"),
        ("\u200f", "RTL-mark"),
        ("\ufeff", "BOM"),
        ("\u202e", "RLO"),
        ("\u2066", "LRI"),
        ("\u200b\ufeff \u200f", "mixed"),
    ],
)
def test_invisible_char_before_prefix_now_recognized(lead, label):
    """Strip leading format characters before matching the trigger prefix."""
    parsed = parse_trigger_any(f"{lead}!qa помоги", ["!"])
    assert parsed is not None, label
    assert parsed.trigger == "qa"
    assert parsed.tail == "помоги"
    # Ordinary input remains recognized as a control.
    assert parse_trigger_any("!qa помоги", ["!"]) is not None


def test_invisible_char_inside_tail_preserved():
    """Preserve invisible characters inside the message tail."""
    parsed = parse_trigger_any("!qa абв\u200bгде", ["!"])
    assert parsed is not None
    assert "\u200b" in parsed.tail


@pytest.mark.django_db
def test_unicode_rtl_body_stored_intact():
    """Store and encode RTL or invisible Unicode without loss."""
    body = "\u200f\u202eمرحبا بالعالم\u200b emoji 🚀"
    team = _team()
    req = _request(team, question=body)
    req.refresh_from_db()
    assert req.question_text == body  # stored without corruption

    token = encode_payload({"tail": body})
    assert decode_payload(token)["tail"] == body  # lossless round trip


@pytest.mark.django_db
def test_reply_to_closed_request_notifies_author():
    """Guide the author to a new request instead of mirroring into a closed one."""
    team = _team()
    req = _request(team, status=RequestStatus.CLOSED)  # previously closed automatically
    client = _client()

    mirror.handle_possible_mirror(_thread_event(ts="100.9"), client)

    # Replace a silent drop with guidance in the thread and no mirror. The
    # notice carries the "Reopen" button, so it is a real message rather than
    # an ephemeral Slack may never deliver.
    assert MirrorEvent.objects.filter(request=req).count() == 0
    client.chat_postEphemeral.assert_not_called()
    client.chat_postMessage.assert_called_once()
    kwargs = client.chat_postMessage.call_args.kwargs
    assert kwargs["thread_ts"] == req.source_root_ts
    assert f"#{req.id}" in kwargs["text"]
    assert f"!{team.trigger}" in kwargs["text"]


@pytest.mark.django_db
def test_reply_to_unrelated_thread_stays_silent():
    """Remain silent for a thread unrelated to any request."""
    _team()
    client = _client()

    mirror.handle_possible_mirror(
        _thread_event(channel="C_OTHER", thread_ts="999.0", ts="999.1"), client
    )
    client.chat_postMessage.assert_not_called()
    client.chat_postEphemeral.assert_not_called()


@pytest.mark.django_db
def test_routing_keyed_by_channel_id_not_name():
    """Route exclusively by stable channel ID rather than mutable name."""
    team = _team()
    req = _request(team)
    # The model stores channel IDs and no mutable channel names.
    field_names = {f.name for f in Request._meta.get_fields()}
    assert "source_channel_id" in field_names
    assert not any("channel_name" in n for n in field_names)

    # A renamed Slack channel continues to emit the same ID.
    client = _client()
    mirror.handle_possible_mirror(_thread_event(), client)
    assert client.chat_postMessage.call_args.kwargs["channel"] == team.internal_channel_id
    assert MirrorEvent.objects.filter(request=req).count() == 1


@pytest.mark.django_db
def test_two_identical_texts_both_mirrored():
    """Deduplicate by source timestamp rather than message text."""
    team = _team()
    req = _request(team)
    client = _client()

    mirror.handle_possible_mirror(_thread_event(text="одинаково", ts="100.1"), client)
    mirror.handle_possible_mirror(_thread_event(text="одинаково", ts="100.2"), client)

    assert client.chat_postMessage.call_count == 2
    assert MirrorEvent.objects.filter(request=req).count() == 2


@pytest.mark.django_db
def test_question_text_stores_40k():
    """The database retains the complete long question text."""
    team = _team()
    big = "ы" * 40000
    req = _request(team, question=big)
    req.refresh_from_db()
    assert len(req.question_text) == 40000


@pytest.mark.django_db
def test_internal_card_truncated_to_2900():
    """The internal card truncates its body to the supported Slack budget."""
    team = _team()
    req = _request(team, question="я" * 40000)
    blocks = internal_post.build(req)
    body_block = blocks[2]["text"]["text"]  # the third block contains the quoted body
    # Account for the quote prefix around the truncated body.
    assert len(body_block) <= 2900 + len("> ")
    assert "обрезан" in body_block


@pytest.mark.django_db
def test_mirror_truncates_long_text():
    """Mirroring truncates long text while preserving its wrapper."""
    team = _team()
    _request(team)
    client = _client()

    mirror.handle_possible_mirror(_thread_event(text="ц" * 40000, ts="100.7"), client)

    posted = client.chat_postMessage.call_args.kwargs["text"]
    # The user prefix wraps a bounded body rather than the full input.
    assert len(posted) < 3300
    assert "обрезано" in posted


def test_long_trigger_tail_capped_under_button_limit():
    """Cap a long trigger tail so signed button values stay valid and bounded."""
    raw_payload = {
        "team_id": 1, "channel": "C", "thread_ts": "1.0", "invocation_ts": "1.0",
        "author": "U", "tail": "x" * 40000,
    }
    # The uncapped token greatly exceeds Slack's limit.
    assert len(encode_payload(raw_payload)) > 40000

    payload = trigger_message._cap_tail(raw_payload)
    token = encode_payload(payload)
    assert len(token) <= 1900  # leave headroom below the hard limit
    # Preserve non-empty context while reducing the tail.
    assert 0 < len(payload["tail"]) < 40000

    blocks = ephemeral.build_create_prompt("qa", payload, prefix="!")
    for btn in blocks[1]["elements"]:
        assert len(btn["value"]) <= 2000
    create_btn = blocks[1]["elements"][0]
    assert create_btn["action_id"] == CREATE_REQUEST_BUTTON

    # The modal can decode and use the capped tail.
    assert decode_payload(create_btn["value"])["tail"] == payload["tail"]


def test_short_tail_not_truncated():
    """Leave a short trigger tail unchanged."""
    payload = {
        "team_id": 1, "channel": "C", "thread_ts": "1.0", "invocation_ts": "1.0",
        "author": "U", "tail": "короткий вопрос",
    }
    assert trigger_message._cap_tail(payload)["tail"] == "короткий вопрос"


@pytest.mark.django_db
def test_adversarial_no_illegal_state():
    """Repeated approval, closing, and invalid payloads preserve legal state."""
    team = _team()
    req = _request(team)
    client = _client(post_ts="1")
    ack = MagicMock()
    body = {"user": {"id": "U_RESP"}}

    def _src_posts():
        return sum(
            1 for c in client.chat_postMessage.call_args_list
            if c.kwargs.get("channel") == "C_SRC"
        )

    # Three deliveries of one view publish exactly one answer.
    for _ in range(3):
        answer.handle_answer_submit(ack, body, _answer_view(req, view_id="V_EVIL"), client)
    assert _src_posts() == 1
    req.refresh_from_db()
    assert req.status == RequestStatus.ANSWERED

    # Closing twice remains idempotent.
    close_body = {"user": {"id": "U_RESP"}, "actions": [{"value": str(req.id)}]}
    answer.handle_close_button(ack, close_body, client)
    posts_after_first_close = client.chat_postMessage.call_count
    answer.handle_close_button(ack, close_body, client)  # repeated click
    assert client.chat_postMessage.call_count == posts_after_first_close
    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED

    # Approval after closure returns validation errors without publishing.
    ack_closed = MagicMock()
    src_before = _src_posts()
    answer.handle_answer_submit(ack_closed, body, _answer_view(req, view_id="V_AFTER"), client)
    assert ack_closed.call_args.kwargs.get("response_action") == "errors"
    assert _src_posts() == src_before

    # A tampered payload returns validation errors without side effects.
    ack_tampered = MagicMock()
    bad_view = _answer_view(req, view_id="V_TAMPER", private_metadata="not.a.valid.token")
    answer.handle_answer_submit(ack_tampered, body, bad_view, client)
    assert ack_tampered.call_args.kwargs.get("response_action") == "errors"


@pytest.mark.django_db
def test_expired_payload_rejected():
    """Reject an expired signed payload without publishing an answer."""
    team = _team()
    req = _request(team)
    client = _client()
    ack = MagicMock()
    body = {"user": {"id": "U_RESP"}}

    # Sign the token one week in the past.
    with freeze_time("2024-01-01 00:00:00"):
        stale_pm = encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        )

    with freeze_time("2024-01-08 00:00:00"):  # one week exceeds the one-day TTL
        view = _answer_view(req, view_id="V_OLD", private_metadata=stale_pm)
        answer.handle_answer_submit(ack, body, view, client)

    assert ack.call_args.kwargs.get("response_action") == "errors"
    client.chat_postMessage.assert_not_called()
    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN


class pytest_mock_slack:  # noqa: N801 - readable context-manager name
    """Replace `tasks.slack_client` with a recording client for one block."""

    def __init__(self, client):
        self.client = client
        self._orig = None

    def __enter__(self):
        self._orig = tasks.slack_client
        tasks.slack_client = self.client
        return self.client

    def __exit__(self, *exc):
        tasks.slack_client = self._orig
        return False
