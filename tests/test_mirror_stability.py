"""Mirror delivery remains idempotent by reserving state before side effects."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient as SdkWebClient

from bolt.handlers import mirror
from core.models import (
    MirrorDirection,
    MirrorEvent,
    MirrorFilesStatus,
    MirrorTextStatus,
    Request,
    RequestStatus,
    Team,
)
from core.services import mirror_files, mirror_pipeline

pytestmark = pytest.mark.django_db


def _team(trigger="qa"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )


def _request(team, *, status=RequestStatus.OPEN, **kw):
    defaults = dict(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        author_name="Тест Автор",
        question_text="вопрос",
        status=status,
        last_activity_at=timezone.now(),
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def _thread_event(text="уточнение", *, channel="C_SRC", thread_ts="100.0", ts="100.1"):
    return {
        "channel": channel,
        "channel_type": "channel",
        "thread_ts": thread_ts,
        "ts": ts,
        "user": "U_AUTH",
        "text": text,
    }


def _real_sdk_client() -> SdkWebClient:
    """Use a real Slack SDK client shape matching the Bolt runtime."""
    return SdkWebClient(token="xoxb-test")


def _wire_files_v2_on_sdk_client(
    client: SdkWebClient, *, file_id: str, filename: str, channel_id: str = "C0TESTINT01"
) -> MagicMock:
    """Record the SDK file-upload call while retaining URL fallback lookup."""
    client.files_info = MagicMock(  # type: ignore[method-assign]
        return_value={
            "file": {
                "id": file_id,
                "name": filename,
                "url_private_download": f"https://files.slack.com/private/{file_id}",
            }
        }
    )
    msg_ts = f"200.{sum(ord(c) for c in file_id) % 900 + 100}"
    upload_mock = MagicMock(
        return_value={
            "files": [
                {
                    "id": f"{file_id}_UP",
                    "shares": {
                        "private": {
                            channel_id: [{"ts": msg_ts}],
                        }
                    },
                }
            ]
        }
    )
    client.files_upload_v2 = upload_mock  # type: ignore[method-assign]
    return upload_mock


def _wire_canonical_replies(client: SdkWebClient, *events: dict) -> None:
    """Provide canonical thread messages to the delivery pipeline."""
    client.conversations_replies = MagicMock(  # type: ignore[method-assign]
        return_value={"messages": list(events)}
    )


def test_p1a_canonical_found_in_long_thread_via_oldest_inclusive():
    """Find a canonical message beyond the first page through a targeted query.

    The stub returns the target only when `oldest` matches its timestamp and
    `inclusive` is enabled, modeling a thread longer than the page limit.
    """
    team = _team()
    req = _request(team)
    event = _thread_event(ts="100.201")
    client = _real_sdk_client()

    def _replies(**kwargs):
        # Without a targeted oldest value, the first page omits the message.
        if kwargs.get("oldest") == "100.201" and kwargs.get("inclusive"):
            return {"messages": [{"ts": "100.0", "text": "root"}, event]}
        return {"messages": [{"ts": "100.0", "text": "root"}]}

    client.conversations_replies = MagicMock(side_effect=_replies)  # type: ignore[method-assign]
    client.chat_postMessage = MagicMock(return_value={"ts": "200.5"})  # type: ignore[method-assign]

    mirror.handle_possible_mirror(event, client)

    mev = MirrorEvent.objects.get(request=req, src_ts="100.201")
    assert mev.text_status == MirrorTextStatus.OK
    assert mev.dst_ts == "200.5"
    # Verify that delivery used the targeted oldest-and-inclusive query.
    call = client.conversations_replies.call_args
    assert call.kwargs.get("oldest") == "100.201"
    assert call.kwargs.get("inclusive") is True


def test_p1a_collect_thread_images_paginates_cursor():
    """Paginate through the whole thread so later images remain selectable."""
    client = _real_sdk_client()

    page1 = {
        "messages": [{"ts": "100.0", "files": [{"id": "F1", "mimetype": "image/png"}]}],
        "response_metadata": {"next_cursor": "CUR2"},
    }
    page2 = {
        "messages": [{"ts": "100.9", "files": [{"id": "F2", "mimetype": "image/png"}]}],
        "response_metadata": {"next_cursor": ""},
    }

    def _replies(**kwargs):
        return page2 if kwargs.get("cursor") == "CUR2" else page1

    client.conversations_replies = MagicMock(side_effect=_replies)  # type: ignore[method-assign]

    images = mirror_files.collect_thread_image_files(
        client, channel_id="C_SRC", thread_ts="100.0"
    )

    ids = {img["id"] for img in images}
    assert ids == {"F1", "F2"}  # both pages were scanned
    assert client.conversations_replies.call_count == 2


def test_mirror_text_failure_leaves_pending_reservation():
    """Keep a failed post reservation pending for Celery redelivery."""
    team = _team()
    req = _request(team)
    event = _thread_event()
    client = _real_sdk_client()
    _wire_canonical_replies(client, event)
    client.chat_postMessage = MagicMock(  # type: ignore[method-assign]
        side_effect=SlackApiError("err", {"error": "channel_not_found"})
    )

    with patch.object(mirror_pipeline, "schedule_deliver_mirror"):
        mirror.handle_possible_mirror(event, client)

    mev = MirrorEvent.objects.get(request=req)
    assert mev.dst_ts == ""
    assert mev.text_status == "pending"
    assert mev.text_attempts == 1


def test_mirror_fills_dst_ts_after_success():
    team = _team()
    req = _request(team)
    event = _thread_event()
    client = _real_sdk_client()
    _wire_canonical_replies(client, event)
    client.chat_postMessage = MagicMock(return_value={"ts": "200.5"})  # type: ignore[method-assign]

    mirror.handle_possible_mirror(event, client)

    events = MirrorEvent.objects.filter(request=req)
    assert events.count() == 1
    assert events.first().dst_ts == "200.5"


def test_mirror_file_share_with_caption_mirrors_text_and_files():
    team = _team()
    req = _request(team)
    client = _real_sdk_client()
    upload_mock = _wire_files_v2_on_sdk_client(client, file_id="F2", filename="screen.png")
    client.chat_postMessage = MagicMock(return_value={"ts": "200.6"})  # type: ignore[method-assign]

    event = _thread_event(
        text="смотрите скрин",
        ts="100.6",
        channel="C_SRC",
        thread_ts="100.0",
    )
    event["subtype"] = "file_share"
    event["files"] = [{"id": "F2", "name": "screen.png"}]

    _wire_canonical_replies(client, event)
    with patch.object(mirror_files, "_download_slack_file", return_value=b"png"):
        mirror.handle_possible_mirror(event, client)

    mev = MirrorEvent.objects.get(request=req, src_ts="100.6")
    assert mev.files_status == MirrorFilesStatus.OK
    assert mev.files_uploaded == ["F2"]
    assert "смотрите скрин" in client.chat_postMessage.call_args.kwargs["text"]
    upload_mock.assert_called_once_with(
        channel="C_INT_qa",
        thread_ts="200.0",
        filename="screen.png",
        content=b"png",
        title="screen.png",
        request_file_info=False,
    )


def test_upload_mirror_files_requires_v2_api_on_real_client_shape():
    """A client without the supported v2 upload API must fail explicitly."""
    client = SimpleNamespace(token="xoxb-test")
    result = mirror_files.upload_mirror_files(
        client,  # type: ignore[arg-type]
        channel_id="C_INT",
        thread_ts="200.0",
        files=[{"id": "F1"}],
    )
    assert result.uploaded == []
    assert result.failed == ["F1"]
    assert "v2" in (result.error or "").lower()


def test_real_sdk_client_has_files_v2_not_legacy_upload_file():
    client = _real_sdk_client()
    assert mirror_files.client_supports_files_v2(client)
    assert not hasattr(client, "upload_file") or not callable(getattr(client, "upload_file", None))


def test_regression_source_image_file_share_mirrors_to_internal():
    """Regression: image-only file_share in source thread was silently dropped."""
    team = Team.objects.create(
        trigger="helpdesk",
        internal_channel_id="C0TESTINT01",
        created_by="t",
    )
    req = Request.objects.create(
        team=team,
        source_channel_id="C0TESTSRC01",
        source_root_ts="100.1",
        source_invocation_ts="100.1",
        internal_thread_ts="200.1",
        author_user_id="U_AUTH",
        author_name="Тест Автор",
        question_text="вопрос",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )
    event = {
        "channel": "C0TESTSRC01",
        "channel_type": "channel",
        "thread_ts": "100.1",
        "ts": "100.2",
        "user": "U_AUTH",
        "subtype": "file_share",
        "files": [{"id": "F_IMG", "name": "screenshot.png", "mimetype": "image/png"}],
    }
    client = _real_sdk_client()
    client.chat_postMessage = MagicMock(return_value={"ts": "200.2"})  # type: ignore[method-assign]
    upload_mock = _wire_files_v2_on_sdk_client(client, file_id="F_IMG", filename="screenshot.png")
    _wire_canonical_replies(client, event)

    with patch.object(mirror_files, "_download_slack_file", return_value=b"png"):
        mirror.handle_possible_mirror(event, client)

    mev = MirrorEvent.objects.get(request=req, src_ts="100.2")
    assert mev.direction == MirrorDirection.SOURCE_TO_INTERNAL
    assert mev.dst_channel_id == "C0TESTINT01"
    assert mev.files_status == MirrorFilesStatus.OK
    assert mev.file_dst_ts
    assert "вложение" in client.chat_postMessage.call_args.kwargs["text"]
    upload_mock.assert_called_once_with(
        channel="C0TESTINT01",
        thread_ts="200.1",
        filename="screenshot.png",
        content=b"png",
        title="screenshot.png",
        request_file_info=False,
    )


def test_regression_source_text_and_image_file_share_mirrors_to_internal():
    """Regression: text+image file_share must call files v2, not silently skip upload."""
    team = Team.objects.create(
        trigger="helpdesk",
        internal_channel_id="C0TESTINT01",
        created_by="t",
    )
    req = Request.objects.create(
        team=team,
        source_channel_id="C0TESTSRC01",
        source_root_ts="100.1",
        source_invocation_ts="100.1",
        internal_thread_ts="200.1",
        author_user_id="U0TESTUSER1",
        author_name="Test User",
        question_text="вопрос",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )
    event = {
        "channel": "C0TESTSRC01",
        "channel_type": "channel",
        "thread_ts": "100.1",
        "ts": "100.3",
        "user": "U0TESTUSER1",
        "text": "тестовое сообщение с файлом",
        "subtype": "file_share",
        "files": [{"id": "F_IMG2", "name": "image.png", "mimetype": "image/png"}],
    }
    client = _real_sdk_client()
    client.chat_postMessage = MagicMock(return_value={"ts": "200.3"})  # type: ignore[method-assign]
    upload_mock = _wire_files_v2_on_sdk_client(
        client, file_id="F_IMG2", filename="image.png"
    )
    _wire_canonical_replies(client, event)

    with patch.object(mirror_files, "_download_slack_file", return_value=b"png-bytes"):
        mirror.handle_possible_mirror(event, client)

    mev = MirrorEvent.objects.get(request=req, src_ts="100.3")
    assert mev.dst_ts == "200.3"
    assert mev.files_status == MirrorFilesStatus.OK
    assert mev.file_dst_ts
    assert "тестовое сообщение с файлом" in client.chat_postMessage.call_args.kwargs["text"]
    upload_mock.assert_called_once_with(
        channel="C0TESTINT01",
        thread_ts="200.1",
        filename="image.png",
        content=b"png-bytes",
        title="image.png",
        request_file_info=False,
    )


def test_regression_text_image_event_without_files_enriched_from_replies():
    """Regression: webhook event carries text only, files only show up in
    `conversations.replies` — must be enriched from there, not skipped."""
    team = Team.objects.create(
        trigger="helpdesk",
        internal_channel_id="C0TESTINT01",
        created_by="t",
    )
    req = Request.objects.create(
        team=team,
        source_channel_id="C0TESTSRC01",
        source_root_ts="100.1",
        source_invocation_ts="100.1",
        internal_thread_ts="200.1",
        author_user_id="U0TESTUSER1",
        author_name="Test User",
        question_text="вопрос",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )
    event = {
        "channel": "C0TESTSRC01",
        "channel_type": "channel",
        "thread_ts": "100.1",
        "ts": "100.4",
        "user": "U0TESTUSER1",
        "text": "тестовое сообщение с картинкой",
    }
    client = _real_sdk_client()
    client.chat_postMessage = MagicMock(return_value={"ts": "200.4"})  # type: ignore[method-assign]
    upload_mock = _wire_files_v2_on_sdk_client(
        client, file_id="F_NEW", filename="image.png"
    )
    client.conversations_replies = MagicMock(  # type: ignore[method-assign]
        return_value={
            "messages": [
                {
                    "ts": "100.4",
                    "text": "тестовое сообщение с картинкой",
                    "files": [{"id": "F_NEW", "name": "image.png"}],
                }
            ]
        }
    )

    with patch.object(mirror_files, "_download_slack_file", return_value=b"img"):
        mirror.handle_possible_mirror(event, client)

    client.conversations_replies.assert_called()
    mev = MirrorEvent.objects.get(request=req, src_ts="100.4")
    assert mev.files_status == MirrorFilesStatus.OK
    assert mev.expected_file_ids == ["F_NEW"]
    upload_mock.assert_called_once()


def test_mirror_files_upload_transient_failure_schedules_retry():
    """Keep transient upload errors pending and schedule a retry."""
    team = _team()
    req = _request(team)
    event = _thread_event(ts="100.7")
    event["files"] = [{"id": "F_FAIL", "name": "x.png"}]

    client = _real_sdk_client()
    _wire_canonical_replies(client, event)
    client.chat_postMessage = MagicMock(return_value={"ts": "200.7"})  # type: ignore[method-assign]
    client.files_info = MagicMock(  # type: ignore[method-assign]
        return_value={
            "file": {
                "id": "F_FAIL",
                "name": "x.png",
                "url_private_download": "https://files/x",
            }
        }
    )
    client.files_upload_v2 = MagicMock(  # type: ignore[method-assign]
        side_effect=SlackApiError("err", {"error": "internal_error"})
    )

    with patch.object(mirror_files, "_download_slack_file", return_value=b"x"), patch.object(
        mirror_pipeline, "schedule_deliver_mirror"
    ) as retry_mock:
        mirror.handle_possible_mirror(event, client)

    mev = MirrorEvent.objects.get(request=req, src_ts="100.7")
    assert mev.files_status == MirrorFilesStatus.PENDING
    assert mev.files_attempts == 1
    assert "F_FAIL" in mev.expected_file_ids
    retry_mock.assert_called_once()
    assert retry_mock.call_args[0][0] == mev.id


@patch("core.services.ops_notify.notify_mirror_failure")
def test_mirror_files_missing_scope_fails_fast_and_alerts(mock_alert):
    """Fail fast and alert when file upload lacks a required Slack scope.

    Regression: `missing_scope` on `files_upload_v2` is a permanent error →
    `files_status=FAILED` IMMEDIATELY (not after 5 retries) + an ops alert on
    the very first hard failure. The text still arrives, while the permanent
    file error reaches FAILED on the first attempt and is never scheduled as
    a transient retry.
    """
    team = _team()
    req = _request(team)
    event = _thread_event(text="смотри скрин", ts="100.9")
    event["files"] = [{"id": "F_SCOPE", "name": "image.png"}]

    client = _real_sdk_client()
    _wire_canonical_replies(client, event)
    client.chat_postMessage = MagicMock(return_value={"ts": "200.9"})  # type: ignore[method-assign]
    client.files_info = MagicMock(  # type: ignore[method-assign]
        return_value={
            "file": {
                "id": "F_SCOPE",
                "name": "image.png",
                "url_private_download": "https://files/scope",
            }
        }
    )
    client.files_upload_v2 = MagicMock(  # type: ignore[method-assign]
        side_effect=SlackApiError(
            "missing_scope",
            {"ok": False, "error": "missing_scope", "needed": "files:write", "provided": "chat:write"},
        )
    )

    with patch.object(mirror_files, "_download_slack_file", return_value=b"png"), patch.object(
        mirror_pipeline, "schedule_deliver_mirror"
    ) as retry_mock:
        mirror.handle_possible_mirror(event, client)

    mev = MirrorEvent.objects.get(request=req, src_ts="100.9")
    assert mev.text_status == "ok"  # text was delivered
    assert mev.files_status == MirrorFilesStatus.FAILED  # file failed immediately
    assert mev.files_attempts == 1  # no repeated transient attempts
    assert "missing_scope" in mev.files_error
    assert "files:write" in mev.files_error  # required scope is retained
    retry_mock.assert_not_called()  # permanent errors are not retried
    mock_alert.assert_called_once()  # alert on the first hard failure


def test_mirror_dedup_via_mirror_event():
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
    client = _real_sdk_client()
    _wire_canonical_replies(client, _thread_event())
    client.chat_postMessage = MagicMock()  # type: ignore[method-assign]

    mirror.handle_possible_mirror(_thread_event(), client)

    client.chat_postMessage.assert_not_called()


def test_deliver_mirror_redelivery_after_success_posts_once():
    """Redelivery of a completed late-ack task must not duplicate side effects.

    A second delivery exits before fetching the source or posting completed text
    and files again.
    """
    team = _team()
    req = _request(team)
    client = _real_sdk_client()
    upload_mock = _wire_files_v2_on_sdk_client(
        client, file_id="F2", filename="screen.png", channel_id=team.internal_channel_id
    )
    client.chat_postMessage = MagicMock(return_value={"ts": "200.6"})  # type: ignore[method-assign]

    event = _thread_event(text="смотрите скрин", ts="100.6")
    event["subtype"] = "file_share"
    event["files"] = [{"id": "F2", "name": "screen.png"}]
    _wire_canonical_replies(client, event)

    with patch.object(mirror_files, "_download_slack_file", return_value=b"png"):
        # The first synchronous delivery completes both text and file phases.
        mirror.handle_possible_mirror(event, client)
        mev = MirrorEvent.objects.get(request=req, src_ts="100.6")
        assert mev.text_status == MirrorTextStatus.OK
        assert mev.files_status == MirrorFilesStatus.OK
        posts_after_first = client.chat_postMessage.call_count
        uploads_after_first = upload_mock.call_count
        replies_after_first = client.conversations_replies.call_count
        dst_ts_after_first = mev.dst_ts

        # Redelivering the same task must perform no additional posting.
        mirror_pipeline.run_deliver_mirror(mev.id, client)

    assert client.chat_postMessage.call_count == posts_after_first
    assert upload_mock.call_count == uploads_after_first
    # The completed-state return happens before canonical source lookup.
    assert client.conversations_replies.call_count == replies_after_first
    assert MirrorEvent.objects.filter(request=req, src_ts="100.6").count() == 1
    mev.refresh_from_db()
    assert mev.dst_ts == dst_ts_after_first


def test_deliver_mirror_redelivery_skips_done_text_uploads_files_once():
    """Resume pending files after text succeeded without reposting that text."""
    team = _team()
    req = _request(team)
    client = _real_sdk_client()
    upload_mock = _wire_files_v2_on_sdk_client(
        client, file_id="F3", filename="doc.pdf", channel_id=team.internal_channel_id
    )
    client.chat_postMessage = MagicMock(return_value={"ts": "201.0"})  # type: ignore[method-assign]

    event = _thread_event(text="вот документ", ts="100.7")
    event["subtype"] = "file_share"
    event["files"] = [{"id": "F3", "name": "doc.pdf"}]
    _wire_canonical_replies(client, event)

    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.7",
        dst_ts="201.0",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.OK,
        files_status=MirrorFilesStatus.PENDING,
        expected_file_ids=["F3"],
    )

    with patch.object(mirror_files, "_download_slack_file", return_value=b"pdf"):
        mirror_pipeline.run_deliver_mirror(mev.id, client)

    mev.refresh_from_db()
    client.chat_postMessage.assert_not_called()  # completed text is not reposted
    upload_mock.assert_called_once()
    assert mev.files_status == MirrorFilesStatus.OK
    assert mev.files_uploaded == ["F3"]


def test_deliver_mirror_files_resume_independently_of_failed_text():
    """A terminal text failure must not block independent file completion.

    Redelivery uploads pending files without retrying failed text.
    """
    team = _team()
    req = _request(team)
    client = _real_sdk_client()
    upload_mock = _wire_files_v2_on_sdk_client(
        client, file_id="F9", filename="report.pdf", channel_id=team.internal_channel_id
    )
    client.chat_postMessage = MagicMock(return_value={"ts": "201.5"})  # type: ignore[method-assign]

    event = _thread_event(text="вот отчёт", ts="100.9")
    event["subtype"] = "file_share"
    event["files"] = [{"id": "F9", "name": "report.pdf"}]
    _wire_canonical_replies(client, event)

    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.9",
        dst_ts="",  # text delivery remains failed
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.FAILED,
        files_status=MirrorFilesStatus.PENDING,
        expected_file_ids=["F9"],
    )

    with patch.object(mirror_files, "_download_slack_file", return_value=b"pdf"):
        mirror_pipeline.run_deliver_mirror(mev.id, client)

    mev.refresh_from_db()
    # Failed text is not reposted, while the attachment completes independently.
    client.chat_postMessage.assert_not_called()
    upload_mock.assert_called_once()
    assert mev.text_status == MirrorTextStatus.FAILED
    assert mev.files_status == MirrorFilesStatus.OK
    assert mev.files_uploaded == ["F9"]


def test_mirror_claims_sending_before_post():
    """Claim pending text as sending before invoking Slack.

    A crash after posting but before recording success then leaves a durable
    sending state and incremented attempt count, preventing duplicate delivery.
    """
    team = _team()
    req = _request(team)
    client = _real_sdk_client()
    _wire_canonical_replies(client, _thread_event())

    observed: dict[str, object] = {}

    def _post(**kwargs):
        # Capture durable state at the Slack call, before recording success.
        row = MirrorEvent.objects.get(request=req)
        observed["status"] = row.text_status
        observed["attempts"] = row.text_attempts
        return {"ts": "200.5"}

    client.chat_postMessage = MagicMock(side_effect=_post)  # type: ignore[method-assign]

    mirror.handle_possible_mirror(_thread_event(), client)

    assert observed["status"] == MirrorTextStatus.SENDING
    assert observed["attempts"] == 1
    mev = MirrorEvent.objects.get(request=req)
    assert mev.text_status == MirrorTextStatus.OK  # success becomes terminal
    assert mev.dst_ts == "200.5"


def test_deliver_mirror_redelivery_on_sending_does_not_repost():
    """Redelivery skips text stuck in sending after a post-before-save crash."""
    team = _team()
    req = _request(team)
    client = _real_sdk_client()
    _wire_canonical_replies(client, _thread_event())
    client.chat_postMessage = MagicMock(return_value={"ts": "200.9"})  # type: ignore[method-assign]

    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.SENDING,
        text_attempts=1,
    )

    mirror_pipeline.run_deliver_mirror(mev.id, client)

    client.chat_postMessage.assert_not_called()
    mev.refresh_from_db()
    assert mev.text_status == MirrorTextStatus.SENDING  # state is not rolled back
    assert mev.text_attempts == 1  # redelivery does not increment attempts


def test_text_claim_second_worker_gets_zero_rowcount():
    """Only one worker can claim the same pending text row."""
    from django.db.models import F

    from core.services.idempotency import conditional_update

    team = _team()
    req = _request(team)
    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.PENDING,
        text_attempts=0,
    )

    def _claim() -> int:
        return conditional_update(
            MirrorEvent.objects.filter(pk=mev.id, text_status=MirrorTextStatus.PENDING),
            text_status=MirrorTextStatus.SENDING,
            text_attempts=F("text_attempts") + 1,
        )

    assert _claim() == 1  # first worker claimed the row
    assert _claim() == 0  # second worker observes the sending state
    mev.refresh_from_db()
    assert mev.text_attempts == 1  # exactly one increment


def test_mirror_crash_after_post_redelivery_posts_once_end_to_end():
    """A crash after Slack posting but before success persistence stays idempotent.

    Claim-before-effect leaves sending state durable, so later recovery never
    posts the same text a second time.
    """
    team = _team()
    req = _request(team)
    client = _real_sdk_client()
    _wire_canonical_replies(client, _thread_event())
    client.chat_postMessage = MagicMock(return_value={"ts": "200.5"})  # type: ignore[method-assign]

    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.PENDING,
        text_attempts=0,
        files_status=MirrorFilesStatus.SKIPPED,
    )

    # Crash while persisting success after the post; the earlier sending claim
    # was already persisted through a conditional update.
    real_save = MirrorEvent.save

    def _save_crashing_on_ok(self, *args, **kwargs):
        fields = kwargs.get("update_fields") or []
        if "text_status" in fields and self.text_status == MirrorTextStatus.OK:
            raise RuntimeError("краш после поста, до персиста OK")
        return real_save(self, *args, **kwargs)

    with patch.object(MirrorEvent, "save", _save_crashing_on_ok):
        with pytest.raises(RuntimeError):
            mirror_pipeline.run_deliver_mirror(mev.id, client)

    # One post occurred and durable state remains safe for recovery.
    assert client.chat_postMessage.call_count == 1
    mev.refresh_from_db()
    assert mev.text_status == MirrorTextStatus.SENDING
    assert mev.text_attempts == 1
    assert mev.dst_ts == ""

    # Recovery redelivery skips text because sending is not pending.
    mirror_pipeline.run_deliver_mirror(mev.id, client)
    assert client.chat_postMessage.call_count == 1  # still exactly one post
    mev.refresh_from_db()
    assert mev.text_attempts == 1  # exactly one increment


def test_mirror_claims_sending_before_files_upload():
    """Claim pending files as sending before the actual upload begins."""
    team = _team()
    req = _request(team)
    client = _real_sdk_client()
    upload_mock = _wire_files_v2_on_sdk_client(client, file_id="F3", filename="a.png")
    client.chat_postMessage = MagicMock(return_value={"ts": "200.7"})  # type: ignore[method-assign]

    event = _thread_event(text="вот файл", ts="100.7")
    event["subtype"] = "file_share"
    event["files"] = [{"id": "F3", "name": "a.png"}]
    _wire_canonical_replies(client, event)

    observed: dict[str, object] = {}

    def _download(*a, **kw):
        row = MirrorEvent.objects.get(request=req, src_ts="100.7")
        observed["status"] = row.files_status
        observed["attempts"] = row.files_attempts
        return b"png"

    with patch.object(mirror_files, "_download_slack_file", side_effect=_download):
        mirror.handle_possible_mirror(event, client)

    assert observed["status"] == MirrorFilesStatus.SENDING
    assert observed["attempts"] == 1
    mev = MirrorEvent.objects.get(request=req, src_ts="100.7")
    assert mev.files_status == MirrorFilesStatus.OK  # success becomes terminal
    upload_mock.assert_called_once()


def test_deliver_mirror_redelivery_on_files_sending_does_not_reupload():
    """Redelivery skips files stuck in sending after an upload-before-save crash."""
    team = _team()
    req = _request(team)
    client = _real_sdk_client()
    upload_mock = _wire_files_v2_on_sdk_client(client, file_id="F4", filename="b.png")
    event = _thread_event(text="ещё файл", ts="100.8")
    event["subtype"] = "file_share"
    event["files"] = [{"id": "F4", "name": "b.png"}]
    _wire_canonical_replies(client, event)

    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.8",
        dst_ts="200.1",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.OK,
        text_attempts=1,
        files_status=MirrorFilesStatus.SENDING,
        files_attempts=1,
        expected_file_ids=["F4"],
    )

    with patch.object(mirror_files, "_download_slack_file", return_value=b"png"):
        mirror_pipeline.run_deliver_mirror(mev.id, client)

    upload_mock.assert_not_called()
    mev.refresh_from_db()
    assert mev.files_status == MirrorFilesStatus.SENDING  # state is not rolled back
    assert mev.files_attempts == 1  # redelivery does not increment attempts


def test_files_claim_second_worker_gets_zero_rowcount():
    """Only one worker can claim the same pending file phase."""
    from core.services.idempotency import conditional_update

    team = _team()
    req = _request(team)
    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.9",
        dst_ts="200.2",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.OK,
        files_status=MirrorFilesStatus.PENDING,
        files_attempts=0,
    )

    def _claim() -> int:
        return conditional_update(
            MirrorEvent.objects.filter(
                pk=mev.id, files_status__in=(MirrorFilesStatus.PENDING, "")
            ),
            files_status=MirrorFilesStatus.SENDING,
        )

    assert _claim() == 1  # first worker claimed the row
    assert _claim() == 0  # second worker observes the sending state
    mev.refresh_from_db()
    assert mev.files_status == MirrorFilesStatus.SENDING
