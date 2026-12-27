"""Shared-thread events must never return to their own conversation as a copy."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from bolt.handlers import edits, mirror
from core.models import MirrorDirection, MirrorEvent, MirrorFilesStatus, MirrorTextStatus, Request, Team
from core.services import mirror_pipeline
from core.tasks import reclaim_mirror_reservations_tick

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _isolated_delivery(settings):
    settings.MIRROR_DELIVER_SYNC = False
    with patch("core.slack_client.slack_client", MagicMock()):
        yield


def _request(*, single_channel=False, destination="C_INT"):
    team = Team.objects.create(trigger="guard", internal_channel_id=destination, created_by="test")
    return Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTHOR",
        question_text="question",
        single_channel=single_channel,
        last_activity_at=timezone.now() - timedelta(days=1),
    )


def _event(*, text="edited reply", files=None):
    event = {"channel": "C_SRC", "ts": "100.1", "thread_ts": "100.0", "user": "U_AUTHOR", "text": text}
    if files:
        event["files"] = files
    return event


def _row(req, *, destination=None, text_status="pending", files_status="pending", delivered=False):
    return MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_channel_id="C_SRC",
        dst_channel_id=destination or req.team.internal_channel_id,
        src_ts="100.1",
        dst_ts="200.1" if delivered else "",
        text_status=text_status,
        files_status=files_status,
        expected_file_ids=["F1"],
        files_uploaded=["F_OLD"] if delivered else [],
        file_dst_ts=["200.2"] if delivered else [],
    )


@pytest.mark.parametrize("single_channel,destination", [(True, "C_INT"), (False, "C_SRC")])
def test_shared_request_does_not_reserve_a_mirror(single_channel, destination, settings):
    """Edits bypassed the ordinary single-channel listener and queued self copies."""
    settings.MIRROR_DELIVER_SYNC = False
    req = _request(single_channel=single_channel, destination=destination)
    previous_activity = req.last_activity_at
    client = MagicMock()
    with patch("core.services.mirror_pipeline.schedule_deliver_mirror") as schedule:
        mirror_pipeline.mirror_message_to_internal(req, _event(files=[{"id": "F1"}]), client)
    assert not MirrorEvent.objects.filter(request=req).exists()
    schedule.assert_not_called()
    assert client.mock_calls == []
    req.refresh_from_db()
    assert req.last_activity_at > previous_activity


@pytest.mark.parametrize("entrypoint", ["run", "schedule"])
@pytest.mark.parametrize("mode", ["single", "same_destination", "changed_destination", "recorded_self"])
@pytest.mark.parametrize(
    "text_status,files_status",
    [("pending", "pending"), ("sending", "sending"), ("failed", "pending"), ("ok", "sending")],
)
def test_queued_shared_deliveries_settle_without_calls_or_retries(
    entrypoint, mode, text_status, files_status, settings
):
    """Existing jobs are canceled at both queue and worker boundaries, including claims."""
    settings.MIRROR_DELIVER_SYNC = False
    req = _request(single_channel=mode == "single", destination="C_SRC" if mode == "same_destination" else "C_INT")
    mev = _row(
        req,
        destination="C_SRC" if mode == "recorded_self" else None,
        text_status=text_status,
        files_status=files_status,
    )
    if mode == "changed_destination":
        # Before channel snapshots this queued row had no verified request destination.
        Request.objects.filter(pk=req.pk).update(internal_channel_id="")
        Team.objects.filter(pk=req.team_id).update(internal_channel_id="C_SRC")
    client = MagicMock()
    with patch("core.tasks.deliver_mirror.apply_async") as schedule:
        if entrypoint == "run":
            mirror_pipeline.run_deliver_mirror(mev.id, client)
        else:
            mirror_pipeline.schedule_deliver_mirror(mev.id, client=client)
        mirror_pipeline.run_deliver_mirror(mev.id, client)
    schedule.assert_not_called()
    assert client.mock_calls == []
    mev.refresh_from_db()
    assert mev.text_status not in ("pending", "sending")
    assert mev.files_status == MirrorFilesStatus.SKIPPED
    if text_status in ("pending", "sending"):
        assert mev.text_status == "skipped"
    assert mev.text_attempts == 0
    assert mev.files_attempts == 0


@pytest.mark.parametrize("files", [[], [{"id": "F1", "mimetype": "image/png"}]])
@pytest.mark.parametrize("existing", ["none", "pending", "delivered"])
def test_shared_reply_edits_and_file_changes_do_not_update_or_enqueue_copies(files, existing):
    """Unchanged text with updated file metadata followed the lazy-mirror path too."""
    req = _request(single_channel=True)
    if existing != "none":
        _row(req, delivered=existing == "delivered", text_status="ok" if existing == "delivered" else "pending")
    client = MagicMock()
    message = _event(text="same text" if files else "edited reply", files=files)
    changed = {"channel": "C_SRC", "message": message, "previous_message": {"text": "same text"}}
    with patch("core.tasks.deliver_mirror.apply_async") as schedule:
        edits.handle_message_changed(changed, client)
    assert client.mock_calls == []
    schedule.assert_not_called()
    req.refresh_from_db()
    assert req.last_activity_at > timezone.now() - timedelta(minutes=1)
    assert MirrorEvent.objects.filter(request=req).count() == (existing != "none")


@pytest.mark.parametrize("status", ["pending", "sending"])
def test_reclaim_shared_legacy_rows_is_terminal_after_one_pass(status):
    """The actual janitor must not leave canceled rows eligible every five minutes."""
    req = _request(single_channel=True)
    mev = _row(req, text_status=status, files_status=status)
    MirrorEvent.objects.filter(pk=mev.id).update(created_at=timezone.now() - timedelta(hours=1))
    with patch("core.tasks.deliver_mirror.apply_async") as schedule:
        reclaim_mirror_reservations_tick()
        reclaim_mirror_reservations_tick()
    schedule.assert_not_called()
    mev.refresh_from_db()
    assert mev.text_status == "skipped"
    assert mev.files_status == MirrorFilesStatus.SKIPPED


def test_shared_root_edit_updates_card_and_preserves_separate_addition():
    """The source remains editable while the explicitly submitted addition survives."""
    req = _request(single_channel=True, destination="C_SRC")
    client = MagicMock()
    edits.handle_message_changed(
        {
            "channel": "C_SRC",
            "message": {"ts": "100.0", "user": "U_AUTHOR", "text": "new question"},
            "previous_message": {"text": "question"},
        },
        client,
    )
    req.refresh_from_db()
    assert req.question_text == "new question"
    client.chat_update.assert_called_once()
    assert client.chat_update.call_args.kwargs["channel"] == "C_SRC"
    assert client.chat_update.call_args.kwargs["ts"] == "200.0"
    client.chat_postMessage.assert_not_called()


def test_shared_deletion_still_removes_preexisting_copies_and_row():
    """Guarding new copies must preserve the PII deletion path for historical copies."""
    req = _request(single_channel=True, destination="C_SRC")
    mev = _row(req, delivered=True, text_status="ok", files_status="ok")
    client = MagicMock()
    edits.handle_message_deleted({"channel": "C_SRC", "deleted_ts": "100.1"}, client)
    assert not MirrorEvent.objects.filter(pk=mev.pk).exists()
    assert [call.kwargs["ts"] for call in client.chat_delete.call_args_list] == ["200.1", "200.2"]


def test_two_channel_delivery_still_posts_text_and_uploads_files():
    """The shared-thread guard must leave genuine channel-to-channel delivery intact."""
    req = _request()
    mev = _row(req)
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.1"}
    client.conversations_replies.return_value = {"messages": [_event(files=[{"id": "F1"}])]}
    from core.services.mirror_files import MirrorFilesUploadResult

    result = MirrorFilesUploadResult(uploaded=["F1"], failed=[], error="", file_message_ts=["200.2"])
    with patch("core.services.mirror_pipeline.upload_mirror_files", return_value=result) as upload:
        mirror_pipeline.run_deliver_mirror(mev.id, client)
    assert client.chat_postMessage.call_args.kwargs["channel"] == "C_INT"
    upload.assert_called_once()
    assert upload.call_args.kwargs["channel_id"] == "C_INT"
    mev.refresh_from_db()
    assert mev.text_status == MirrorTextStatus.OK
    assert mev.files_status == MirrorFilesStatus.OK


def test_same_destination_without_flag_preserves_top_level_activity():
    """The public mirror caller also sees a legacy row with a missing shared flag."""
    req = _request(destination="C_SRC")
    with patch("core.tasks.deliver_mirror.apply_async") as schedule:
        mirror.handle_possible_mirror(_event(), MagicMock())
    schedule.assert_not_called()
    req.refresh_from_db()
    assert req.last_activity_at > timezone.now() - timedelta(minutes=1)


def test_frozen_destination_survives_team_configuration_change():
    """A new request remains tied to its recorded channel after a team setting change."""
    req = _request()
    assert req.internal_channel_id == "C_INT"
    Team.objects.filter(pk=req.team_id).update(internal_channel_id="C_SRC")
    req.refresh_from_db()
    client = MagicMock()
    with patch("core.tasks.deliver_mirror.apply_async") as schedule:
        mirror_pipeline.mirror_message_to_internal(req, _event(), client)
    schedule.assert_called_once()
    assert MirrorEvent.objects.get(request=req).dst_channel_id == "C_INT"


def test_resolution_invoker_edit_does_not_replace_someone_elses_root_question():
    """A caller below another person's question is not the author of that question."""
    req = _request(single_channel=True, destination="C_SRC")
    req.resolution_workflow = True
    req.source_invocation_ts = "100.1"
    req.question_addition = "Approved details"
    req.save(update_fields=["resolution_workflow", "source_invocation_ts", "question_addition"])
    client = MagicMock()
    edits.handle_message_changed(
        {
            "channel": "C_SRC",
            "message": _event(text="Invoker changed their call"),
            "previous_message": {"text": "call"},
        },
        client,
    )
    req.refresh_from_db()
    assert req.question_text == "question"
    assert req.question_addition == "Approved details"
    assert client.mock_calls == []


def test_resolution_root_edit_preserves_addition_and_frozen_card_channel():
    """Editing the linked root never overwrites the independently approved form text."""
    req = _request()
    req.resolution_workflow = True
    req.internal_channel_id = "C_FROZEN"
    req.question_addition = "Approved details"
    req.source_status_ts = "100.2"
    req.save(update_fields=["resolution_workflow", "internal_channel_id", "question_addition", "source_status_ts"])
    client = MagicMock()
    client.conversations_info.return_value = {"channel": {"is_private": False}}
    edits.handle_message_changed(
        {
            "channel": "C_SRC",
            "message": {"ts": "100.0", "user": "U_AUTHOR", "text": "Updated root question"},
            "previous_message": {"text": "question"},
        },
        client,
    )
    req.refresh_from_db()
    assert req.question_text == "Updated root question"
    assert req.question_addition == "Approved details"
    internal, status = [call.kwargs for call in client.chat_update.call_args_list]
    assert internal["channel"] == "C_FROZEN" and "Updated root question" in str(internal["blocks"])
    assert status["channel"] == "C_SRC" and status["ts"] == "100.2"
    assert "Approved details" not in str(status) and req.card_refresh_at is None


def test_private_resolution_root_edit_does_not_reveal_hidden_source_text():
    """A hidden private root remains hidden when its author edits it later."""
    req = _request()
    req.resolution_workflow = True
    req.share_source_context = False
    req.save(update_fields=["resolution_workflow", "share_source_context"])
    client = MagicMock()
    edits.handle_message_changed(
        {
            "channel": "C_SRC",
            "message": {"ts": "100.0", "user": "U_AUTHOR", "text": "PRIVATE UPDATED TEXT"},
            "previous_message": {"text": "question"},
        },
        client,
    )
    req.refresh_from_db()
    assert req.question_text == "question"
    assert client.mock_calls == []


@pytest.mark.parametrize("status", ["resolved", "closed"])
def test_terminal_resolution_does_not_replicate_new_edits(status):
    """A resolved resolution promises to stop following the discussion until reopening."""
    req = _request()
    req.resolution_workflow = True
    req.status = status
    req.save(update_fields=["resolution_workflow", "status"])
    _row(req, delivered=True, text_status="ok", files_status="ok")
    client = MagicMock()
    edits.handle_message_changed({"channel": "C_SRC", "message": _event(), "previous_message": {"text": "old"}}, client)
    assert client.mock_calls == []


def test_guard_preserves_already_delivered_receipts():
    """Guarding delivery does not rewrite history or remove published copies in bulk."""
    req = _request(single_channel=True)
    mev = _row(req, delivered=True, text_status="ok", files_status="ok")
    client = MagicMock()
    mirror_pipeline.run_deliver_mirror(mev.id, client)
    mev.refresh_from_db()
    assert mev.dst_ts == "200.1"
    assert mev.text_status == "ok"
    assert mev.files_status == "ok"
    assert mev.files_uploaded == ["F_OLD"]
    assert mev.file_dst_ts == ["200.2"]
    assert client.mock_calls == []


def test_existing_two_channel_edit_still_updates_delivered_copy():
    """A real two-channel request keeps its existing mirror synchronized in place."""
    req = _request()
    _row(req, delivered=True, text_status="ok", files_status="ok")
    client = MagicMock()
    edits.handle_message_changed({"channel": "C_SRC", "message": _event(), "previous_message": {"text": "old"}}, client)
    payload = client.chat_update.call_args.kwargs
    assert payload["channel"] == "C_INT"
    assert payload["ts"] == "200.1"
    assert "edited reply" in payload["text"]
    client.chat_postMessage.assert_not_called()


@pytest.mark.parametrize("entrypoint", ["run", "schedule", "reserve"])
def test_terminal_resolution_cancels_unsent_queue(entrypoint):
    """A queued message from a completed period must not arrive after resolution."""
    req = _request()
    req.resolution_workflow = True
    req.status = "resolved"
    req.save(update_fields=["resolution_workflow", "status"])
    client = MagicMock()
    with patch("core.tasks.deliver_mirror.apply_async") as schedule:
        if entrypoint == "reserve":
            mirror_pipeline.mirror_message_to_internal(req, _event(), client)
            assert not MirrorEvent.objects.filter(request=req).exists()
        else:
            mev = _row(req)
            if entrypoint == "run":
                mirror_pipeline.run_deliver_mirror(mev.id, client)
            else:
                mirror_pipeline.schedule_deliver_mirror(mev.id, client=client)
            mev.refresh_from_db()
            assert mev.text_status == "skipped"
            assert mev.files_status == MirrorFilesStatus.SKIPPED
    assert client.mock_calls == []
    schedule.assert_not_called()


def test_terminal_resolution_finishes_attachments_of_acknowledged_text():
    """Resolving just after text delivery must not strand the already-promised files."""
    req = _request()
    req.resolution_workflow = True
    req.status = "resolved"
    req.save(update_fields=["resolution_workflow", "status"])
    mev = _row(req, delivered=True, text_status="ok", files_status="pending")
    client = MagicMock()
    client.conversations_replies.return_value = {"messages": [_event(files=[{"id": "F1"}])]}
    from core.services.mirror_files import MirrorFilesUploadResult

    result = MirrorFilesUploadResult(uploaded=["F1"], failed=[], error="", file_message_ts=["200.3"])
    with patch("core.services.mirror_pipeline.upload_mirror_files", return_value=result) as upload:
        mirror_pipeline.run_deliver_mirror(mev.id, client)
    client.chat_postMessage.assert_not_called()
    upload.assert_called_once()
    mev.refresh_from_db()
    assert mev.files_status == MirrorFilesStatus.OK


def test_attachment_failure_note_uses_the_recorded_request_channel():
    """Failure fallback must not leak source links into a newly configured team channel."""
    req = _request()
    req.internal_channel_id = "C_FROZEN"
    req.save(update_fields=["internal_channel_id"])
    client = MagicMock()
    mirror_pipeline._post_files_fallback_note(
        client,
        req,
        [{"id": "F1", "name": "image.png", "permalink": "https://slack.com/file/F1"}],
        pending=["F1"],
    )
    assert client.chat_postMessage.call_args.kwargs["channel"] == "C_FROZEN"


def test_two_channel_reverse_mirror_edit_still_updates_the_source_copy():
    """An internal-to-source answer has source=team; that alone never makes it a self copy."""
    req = _request()
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.INTERNAL_TO_SOURCE,
        src_channel_id="C_INT",
        dst_channel_id="C_SRC",
        src_ts="200.1",
        dst_ts="100.2",
        text_status="ok",
        files_status="ok",
    )
    client = MagicMock()
    edits.handle_message_changed(
        {
            "channel": "C_INT",
            "message": {"ts": "200.1", "thread_ts": "200.0", "user": "U_RESP", "text": "updated answer"},
            "previous_message": {"text": "answer"},
        },
        client,
    )
    client.chat_update.assert_called_once()
    assert client.chat_update.call_args.kwargs["channel"] == "C_SRC"
    assert client.chat_update.call_args.kwargs["ts"] == "100.2"


def test_reopen_does_not_release_messages_from_previous_period():
    req = _request()
    req.resolution_workflow = True
    req.work_period = 2
    req.save()
    mev = _row(req)
    req.episodes.create(seq=2, kind="reopen", started_at=timezone.now())
    client = MagicMock()
    mirror_pipeline.run_deliver_mirror(mev.id, client)
    mev.refresh_from_db()
    assert mev.text_status == "skipped" and mev.files_status == "skipped"
    assert not client.mock_calls


def test_legacy_same_channel_with_stale_flag_has_no_send_or_clarify_action():
    from bolt.blocks.internal_post import build
    from bolt.constants import ANSWER_REQUEST_BUTTON, CLARIFY_REQUEST_BUTTON, MARK_ANSWERED_BUTTON

    req = _request(destination="C_SRC")
    blocks = build(req)
    actions = {e["action_id"] for block in blocks if block["type"] == "actions" for e in block["elements"]}
    assert MARK_ANSWERED_BUTTON in actions and not {ANSWER_REQUEST_BUTTON, CLARIFY_REQUEST_BUTTON} & actions
    assert "> question" not in str(blocks)


def test_legacy_same_channel_with_stale_flag_cannot_post_an_old_draft():
    from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK
    from bolt.handlers.answer import handle_answer_button, handle_answer_submit
    from core.services.payload import encode_payload

    req = _request(destination="C_SRC")
    body = {"user": {"id": "U_RESP"}, "trigger_id": "T", "actions": [{"value": str(req.pk)}]}
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_RESP"]}
    view = {
        "private_metadata": encode_payload({"request_id": req.pk}),
        "state": {"values": {ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "old draft"}}}},
    }
    handle_answer_button(MagicMock(), body, client)
    client.views_open.assert_not_called()
    assert client.chat_postEphemeral.call_args.kwargs["thread_ts"] == req.source_root_ts
    ack = MagicMock()
    handle_answer_submit(ack, body, view, client)
    assert ANSWER_TEXT_BLOCK in ack.call_args.kwargs["errors"]
    client.chat_postMessage.assert_not_called()
    client.files_upload_v2.assert_not_called()
    req.refresh_from_db()
    assert req.status == "open"
