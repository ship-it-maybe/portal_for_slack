"""Explicit attachment selection for answers from the internal channel.

Cover three levels:
- the modal builder exposes checkboxes only when images exist;
- `collect_thread_image_files` filters, deduplicates, caps, and shapes results;
- `handle_answer_submit` idempotently forwards only selected files to the source
  thread, while permanent errors notify the operator without duplicating text.
"""

from unittest.mock import MagicMock, patch

import pytest
from slack_sdk.errors import SlackApiError

from bolt.blocks import answer_modal, clarify_modal
from bolt.constants import (
    ANSWER_FILES_ACTION,
    ANSWER_FILES_BLOCK,
    ANSWER_TEXT_ACTION,
    ANSWER_TEXT_BLOCK,
    CLARIFY_FILES_ACTION,
    CLARIFY_FILES_BLOCK,
    CLARIFY_TEXT_ACTION,
    CLARIFY_TEXT_BLOCK,
)
from bolt.handlers.answer import (
    handle_answer_button,
    handle_answer_submit,
    handle_clarify_submit,
)
from core.models import MirrorDirection, MirrorEvent, MirrorFilesStatus, Request, RequestStatus, Team
from core.services import mirror_files
from core.services.mirror_files import collect_thread_image_files
from core.services.payload import encode_payload

pytestmark = pytest.mark.django_db


def _team():
    return Team.objects.create(trigger="at", internal_channel_id="C_INT", created_by="t")


def _request(team):
    return Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTHOR",
        question_text="вопрос",
        status=RequestStatus.OPEN,
    )


def _image(file_id: str, name: str = "img.png", **extra) -> dict:
    base = {
        "id": file_id,
        "name": name,
        "mimetype": "image/png",
        "filetype": "png",
        "url_private_download": f"https://files.slack/{file_id}",
        "size": 1234,
    }
    base.update(extra)
    return base


def _view(req, text="ответ команды", selected_file_ids=None):
    values = {ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": text}}}
    if selected_file_ids is not None:
        values[ANSWER_FILES_BLOCK] = {
            ANSWER_FILES_ACTION: {
                "selected_options": [{"value": fid} for fid in selected_file_ids]
            }
        }
    return {
        "state": {"values": values},
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }


def _submit_client(thread_files):
    """Record a channel member client whose thread contains attachments."""
    client = MagicMock()
    client.token = "xoxb-test"
    client.conversations_members.return_value = {"members": ["U_RESPONDER"]}
    client.conversations_replies.return_value = {
        "messages": [{"ts": "200.0", "files": thread_files}]
    }
    return client


def test_modal_without_images_has_no_files_block():
    view = answer_modal.build(request_id=1, private_metadata="pm", files=[])
    block_ids = [b.get("block_id") for b in view["blocks"]]
    assert ANSWER_FILES_BLOCK not in block_ids
    # Without files, two input blocks are followed by workflow guidance.
    assert len(view["blocks"]) == 3
    context_blocks = [b for b in view["blocks"] if b["type"] == "context"]
    assert context_blocks
    assert "Отдельной кнопки" in context_blocks[0]["elements"][0]["text"]


def test_modal_with_images_adds_checkboxes_block():
    files = [_image("F1", "one.png"), _image("F2", "two.jpg")]
    view = answer_modal.build(request_id=7, private_metadata="pm", files=files)

    hint_blocks = [
        b for b in view["blocks"]
        if b["type"] == "context" and "Отметьте картинки" in b["elements"][0]["text"]
    ]
    assert hint_blocks, "Show the context hint when files are available."

    files_block = next(b for b in view["blocks"] if b.get("block_id") == ANSWER_FILES_BLOCK)
    assert files_block["type"] == "input"
    assert files_block["optional"] is True
    element = files_block["element"]
    assert element["type"] == "checkboxes"
    assert element["action_id"] == ANSWER_FILES_ACTION
    opts = element["options"]
    assert [o["value"] for o in opts] == ["F1", "F2"]
    assert [o["text"]["text"] for o in opts] == ["one.png", "two.jpg"]


def test_modal_caps_to_10_and_adds_context_note():
    files = [_image(f"F{i}", f"f{i}.png") for i in range(13)]
    view = answer_modal.build(request_id=7, private_metadata="pm", files=files)

    files_block = next(b for b in view["blocks"] if b.get("block_id") == ANSWER_FILES_BLOCK)
    opts = files_block["element"]["options"]
    assert len(opts) == 10
    # Only the most recent ten files, F3 through F12, are shown.
    assert [o["value"] for o in opts] == [f"F{i}" for i in range(3, 13)]
    context_blocks = [b for b in view["blocks"] if b["type"] == "context"]
    assert len(context_blocks) >= 2
    limit_note = next(
        b for b in context_blocks if "последние 10" in b["elements"][0]["text"]
    )
    assert limit_note


def test_modal_truncates_long_filename_label():
    long_name = "a" * 200 + ".png"
    view = answer_modal.build(request_id=7, private_metadata="pm", files=[_image("F1", long_name)])
    files_block = next(b for b in view["blocks"] if b.get("block_id") == ANSWER_FILES_BLOCK)
    label = files_block["element"]["options"][0]["text"]["text"]
    assert len(label) <= 75


def test_collect_filters_dedupes_and_returns_fields():
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [
            {"files": [_image("F1", "a.png"), {"id": "DOC", "name": "x.pdf",
                                               "mimetype": "application/pdf", "filetype": "pdf"}]},
            {"files": [_image("F1", "a.png"), _image("F2", "b.gif",
                                                     mimetype="", filetype="gif")]},
            {"text": "no files"},
        ]
    }

    files = collect_thread_image_files(client, channel_id="C_INT", thread_ts="200.0")

    assert [f["id"] for f in files] == ["F1", "F2"]  # The PDF is filtered and F1 is deduplicated.
    f1 = files[0]
    assert set(f1.keys()) == {"id", "name", "url_private_download", "mimetype", "size"}
    assert f1["url_private_download"] == "https://files.slack/F1"
    client.conversations_replies.assert_called_once_with(
        channel="C_INT", ts="200.0", limit=200, cursor=None
    )


def test_collect_caps_to_last_10():
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [{"files": [_image(f"F{i}") for i in range(15)]}]
    }
    files = collect_thread_image_files(client, channel_id="C_INT", thread_ts="200.0", limit=10)
    assert len(files) == 10
    assert [f["id"] for f in files] == [f"F{i}" for i in range(5, 15)]


def test_collect_empty_when_no_thread():
    client = MagicMock()
    assert collect_thread_image_files(client, channel_id="", thread_ts="200.0") == []
    client.conversations_replies.assert_not_called()


def test_collect_thread_images_cached_within_ttl():
    """Opening and submitting one modal should scan its Slack thread only once.

    Both calls to `collect_thread_image_files` occur within the cache TTL and
    share a key derived from channel, thread timestamp, and request ID. This
    prevents the full internal thread from being scanned twice per action.
    """
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [{"files": [_image("F1", "a.png")]}]
    }

    first = collect_thread_image_files(client, channel_id="C_INT", thread_ts="200.0")
    second = collect_thread_image_files(client, channel_id="C_INT", thread_ts="200.0")

    assert [f["id"] for f in first] == ["F1"]
    assert first == second
    assert client.conversations_replies.call_count == 1


def test_collect_thread_images_cache_keyed_by_thread_and_request():
    """Different threads and requests must not share attachment cache entries."""
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [{"files": [_image("F1", "a.png")]}]
    }
    collect_thread_image_files(client, channel_id="C_INT", thread_ts="200.0", request_id=1)

    client.conversations_replies.return_value = {
        "messages": [{"files": [_image("F2", "b.png")]}]
    }
    other_thread = collect_thread_image_files(
        client, channel_id="C_INT", thread_ts="300.0", request_id=1
    )
    other_request = collect_thread_image_files(
        client, channel_id="C_INT", thread_ts="200.0", request_id=2
    )

    assert [f["id"] for f in other_thread] == ["F2"]
    assert [f["id"] for f in other_request] == ["F2"]
    assert client.conversations_replies.call_count == 3


def test_collect_thread_images_falls_back_to_scan_when_cache_unavailable():
    """A cache outage must degrade to direct scans without escaping errors."""
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [{"files": [_image("F1", "a.png")]}]
    }

    with patch.object(mirror_files.cache, "get", side_effect=RuntimeError("redis down")), \
         patch.object(mirror_files.cache, "set", side_effect=RuntimeError("redis down")):
        first = collect_thread_image_files(client, channel_id="C_INT", thread_ts="200.0")
        second = collect_thread_image_files(client, channel_id="C_INT", thread_ts="200.0")

    assert [f["id"] for f in first] == ["F1"]
    assert [f["id"] for f in second] == ["F1"]
    # Neither call can read or populate the cache, so both perform direct scans.
    assert client.conversations_replies.call_count == 2


def test_collect_excludes_mirrored_dst_ts_messages():
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.5",
        dst_ts="200.5",
        src_channel_id="C_SRC",
        dst_channel_id="C_INT",
    )
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [
            {"ts": "200.5", "files": [_image("F_MIRROR", "from-source.png")]},
            {"ts": "200.6", "files": [_image("F_OPS", "operator.png")]},
        ]
    }

    files = collect_thread_image_files(
        client, channel_id="C_INT", thread_ts="200.0", request_id=req.id
    )

    assert [f["id"] for f in files] == ["F_OPS"]


def test_collect_excludes_mirrored_file_in_separate_upload_message():
    """Exclude an uploaded image posted separately from the mirrored text."""
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.5",
        dst_ts="200.5",
        src_channel_id="C_SRC",
        dst_channel_id="C_INT",
        expected_file_ids=["F_SRC"],
        files_uploaded=["F_SRC"],
        files_status=MirrorFilesStatus.OK,
        file_dst_ts=["200.55"],
    )
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [
            {"ts": "200.5", "text": "mirrored text", "files": []},
            {"ts": "200.55", "files": [_image("F_MIRROR_INT", "from-source.png")]},
            {"ts": "200.6", "files": [_image("F_OPS", "operator.png")]},
        ]
    }

    files = collect_thread_image_files(
        client, channel_id="C_INT", thread_ts="200.0", request_id=req.id
    )

    assert [f["id"] for f in files] == ["F_OPS"]


def test_collect_legacy_window_excludes_file_after_mirror_text_without_file_dst_ts():
    """Use the proximity fallback for legacy mirror events without file timestamps."""
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.5",
        dst_ts="200.5",
        src_channel_id="C_SRC",
        dst_channel_id="C_INT",
        expected_file_ids=["F_SRC"],
        files_uploaded=["F_SRC"],
        files_status=MirrorFilesStatus.OK,
        file_dst_ts=[],
    )
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [
            {"ts": "200.5", "text": "mirrored text", "files": []},
            {"ts": "200.51", "files": [_image("F_MIRROR_INT", "from-source.png")]},
            {"ts": "200.6", "files": [_image("F_OPS", "operator.png")]},
        ]
    }

    files = collect_thread_image_files(
        client, channel_id="C_INT", thread_ts="200.0", request_id=req.id
    )

    assert [f["id"] for f in files] == ["F_OPS"]


def test_collect_excludes_bot_file_message_even_without_file_dst_ts():
    """Exclude bot-uploaded mirror artifacts even without returned timestamps.

    Slack may omit the upload timestamp and the legacy proximity fallback may
    miss a delayed file message. Bot identity still distinguishes mirror
    artifacts from files posted by an operator in the internal thread.
    """
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.5",
        dst_ts="200.5",
        src_channel_id="C_SRC",
        dst_channel_id="C_INT",
        expected_file_ids=["F_SRC"],
        files_uploaded=["F_SRC"],
        files_status=MirrorFilesStatus.OK,
        file_dst_ts=[],
    )
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [
            {"ts": "200.26", "text": "text 26"},
            {"ts": "200.27", "text": "text 27"},
            {"ts": "200.28", "text": "mirrored text", "files": []},
            {
                "ts": "200.29",
                "bot_id": "B_MIRROR",
                "files": [_image("F_MIRROR_INT", "from-source.png")],
            },
            {
                "ts": "200.30",
                "user": "U_OPERATOR",
                "files": [_image("F_OPS", "operator.png")],
            },
        ]
    }

    files = collect_thread_image_files(
        client, channel_id="C_INT", thread_ts="200.0", request_id=req.id
    )

    assert [f["id"] for f in files] == ["F_OPS"]


def test_collect_bot_message_filter_applies_without_request_id():
    """Hide bot files even when no request ID is available for mirror lookup."""
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [
            {"ts": "200.5", "bot_id": "B_MIRROR", "files": [_image("F_MIRROR")]},
            {"ts": "200.6", "subtype": "bot_message", "files": [_image("F_BOT_SUBTYPE")]},
            {"ts": "200.7", "user": "U_OPERATOR", "files": [_image("F_OPS")]},
        ]
    }

    files = collect_thread_image_files(client, channel_id="C_INT", thread_ts="200.0")

    assert [f["id"] for f in files] == ["F_OPS"]


def test_collect_without_request_id_includes_all_images():
    """Without a request ID, retain compatible handling of ordinary user images."""
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [
            {"ts": "200.5", "files": [_image("F_MIRROR", "from-source.png")]},
            {"ts": "200.6", "files": [_image("F_OPS", "operator.png")]},
        ]
    }

    files = collect_thread_image_files(client, channel_id="C_INT", thread_ts="200.0")

    assert [f["id"] for f in files] == ["F_MIRROR", "F_OPS"]


def test_answer_button_excludes_mirrored_images_from_modal(monkeypatch):
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.5",
        dst_ts="200.5",
        src_channel_id="C_SRC",
        dst_channel_id="C_INT",
    )
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_RESPONDER"]}
    client.conversations_replies.return_value = {
        "messages": [
            {"ts": "200.5", "files": [_image("F_MIRROR")]},
            {"ts": "200.6", "files": [_image("F_OPS")]},
        ]
    }
    ack = MagicMock()
    body = {
        "trigger_id": "T1",
        "user": {"id": "U_RESPONDER"},
        "actions": [{"value": str(req.id)}],
    }

    client.views_open.return_value = {"view": {"id": "V1"}}

    handle_answer_button(ack, body, client)

    # Attachments arrive in a second `views_update` step. Open the modal before
    # the three-second trigger deadline, then populate files after the scan.
    view = client.views_update.call_args.kwargs["view"]
    files_block = next(
        (b for b in view["blocks"] if b.get("block_id") == ANSWER_FILES_BLOCK),
        None,
    )
    assert files_block is not None
    assert [o["value"] for o in files_block["element"]["options"]] == ["F_OPS"]


def test_answer_button_scan_failure_opens_modal_without_files():
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_RESPONDER"]}
    client.conversations_replies.side_effect = SlackApiError(
        "missing_scope",
        {"error": "missing_scope", "needed": "files:read"},
    )
    ack = MagicMock()
    body = {
        "trigger_id": "T1",
        "user": {"id": "U_RESPONDER"},
        "actions": [{"value": str(req.id)}],
    }

    handle_answer_button(ack, body, client)

    client.views_open.assert_called_once()
    view = client.views_open.call_args.kwargs["view"]
    block_ids = [b.get("block_id") for b in view["blocks"]]
    assert ANSWER_FILES_BLOCK not in block_ids
    client.chat_postEphemeral.assert_called_once()
    assert "вложения" in client.chat_postEphemeral.call_args.kwargs["text"]


def test_submit_uploads_only_selected_to_source(monkeypatch):
    team = _team()
    req = _request(team)
    monkeypatch.setattr(mirror_files, "_download_slack_file", lambda url, token, **kw: b"IMGBYTES")

    client = _submit_client([_image("F1", "keep.png"), _image("F2", "skip.png")])
    handle_answer_submit(MagicMock(), {"user": {"id": "U_RESPONDER"}},
                         _view(req, selected_file_ids=["F1"]), client)

    # The answer text is posted to the source thread.
    source_posts = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    ]
    assert source_posts, "Post the reply in the original thread."

    # Exactly the selected file F1 is uploaded to the source thread.
    assert client.files_upload_v2.call_count == 1
    up = client.files_upload_v2.call_args.kwargs
    assert up["channel"] == "C_SRC"
    assert up["thread_ts"] == "100.0"
    assert up["filename"] == "keep.png"
    assert up["content"] == b"IMGBYTES"


def test_submit_empty_selection_uploads_nothing(monkeypatch):
    team = _team()
    req = _request(team)
    monkeypatch.setattr(mirror_files, "_download_slack_file", lambda url, token, **kw: b"X")

    client = _submit_client([_image("F1")])
    handle_answer_submit(MagicMock(), {"user": {"id": "U_RESPONDER"}},
                         _view(req, selected_file_ids=[]), client)

    client.files_upload_v2.assert_not_called()
    assert client.chat_postMessage.called  # text is still delivered


def test_submit_no_files_block_uploads_nothing(monkeypatch):
    team = _team()
    req = _request(team)
    monkeypatch.setattr(mirror_files, "_download_slack_file", lambda url, token, **kw: b"X")

    client = _submit_client([_image("F1")])
    # None means the modal had no attachment block because it contained no images.
    handle_answer_submit(MagicMock(), {"user": {"id": "U_RESPONDER"}},
                         _view(req, selected_file_ids=None), client)

    client.files_upload_v2.assert_not_called()
    assert client.chat_postMessage.called


def test_submit_is_idempotent_no_double_upload(monkeypatch):
    team = _team()
    req = _request(team)
    monkeypatch.setattr(mirror_files, "_download_slack_file", lambda url, token, **kw: b"IMG")

    client = _submit_client([_image("F1", "keep.png")])
    view = _view(req, selected_file_ids=["F1"])
    body = {"user": {"id": "U_RESPONDER"}}

    handle_answer_submit(MagicMock(), body, view, client)
    handle_answer_submit(MagicMock(), body, view, client)  # repeated delivery

    assert client.files_upload_v2.call_count == 1


def test_submit_missing_scope_warns_operator_and_no_text_dupe(monkeypatch):
    team = _team()
    req = _request(team)
    monkeypatch.setattr(mirror_files, "_download_slack_file", lambda url, token, **kw: b"IMG")

    client = _submit_client([_image("F1", "keep.png")])
    client.files_upload_v2.side_effect = SlackApiError(
        "missing_scope",
        {"error": "missing_scope", "needed": "files:write", "provided": "chat:write"},
    )

    handle_answer_submit(MagicMock(), {"user": {"id": "U_RESPONDER"}},
                         _view(req, selected_file_ids=["F1"]), client)

    # The source receives the text once; an upload failure must not duplicate it.
    source_posts = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    ]
    assert len(source_posts) == 1
    # The operator receives an ephemeral access or availability warning.
    assert client.chat_postEphemeral.called
    ephemeral_texts = " ".join(
        str(c.kwargs.get("text", "")) for c in client.chat_postEphemeral.call_args_list
    )
    assert "доступ" in ephemeral_texts or "недоступна" in ephemeral_texts


def _clarify_view(req, text="уточнение", selected_file_ids=None):
    values = {CLARIFY_TEXT_BLOCK: {CLARIFY_TEXT_ACTION: {"value": text}}}
    if selected_file_ids is not None:
        values[CLARIFY_FILES_BLOCK] = {
            CLARIFY_FILES_ACTION: {
                "selected_options": [{"value": fid} for fid in selected_file_ids]
            }
        }
    return {
        "id": "V_CL",
        "state": {"values": values},
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }


def test_clarify_modal_with_images_adds_checkboxes_block():
    files = [_image("F1", "one.png"), _image("F2", "two.jpg")]
    view = clarify_modal.build(request_id=3, private_metadata="pm", files=files)

    files_block = next(b for b in view["blocks"] if b.get("block_id") == CLARIFY_FILES_BLOCK)
    assert files_block["label"]["text"] == "Приложить к уточнению"
    opts = files_block["element"]["options"]
    assert [o["value"] for o in opts] == ["F1", "F2"]


def test_clarify_modal_without_images_has_no_files_block():
    view = clarify_modal.build(request_id=1, private_metadata="pm", files=[])
    block_ids = [b.get("block_id") for b in view["blocks"]]
    assert CLARIFY_FILES_BLOCK not in block_ids


def test_clarify_submit_uploads_only_selected_to_source(monkeypatch):
    team = _team()
    req = _request(team)
    req.author_name = "Автор"
    req.save(update_fields=["author_name"])
    monkeypatch.setattr(
        "bolt.handlers.answer._user_in_internal_channel", lambda *a, **k: True
    )
    monkeypatch.setattr("bolt.handlers.answer.mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(
        "bolt.handlers.answer.fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Оператор", department=""),
    )
    monkeypatch.setattr(mirror_files, "_download_slack_file", lambda url, token, **kw: b"IMG")

    client = _submit_client([_image("F1", "keep.png"), _image("F2", "skip.png")])
    handle_clarify_submit(
        MagicMock(),
        {"user": {"id": "U_RESPONDER"}},
        _clarify_view(req, selected_file_ids=["F1"]),
        client,
    )

    assert client.files_upload_v2.call_count == 1
    up = client.files_upload_v2.call_args.kwargs
    assert up["channel"] == "C_SRC"
    assert up["thread_ts"] == "100.0"
    assert up["filename"] == "keep.png"
