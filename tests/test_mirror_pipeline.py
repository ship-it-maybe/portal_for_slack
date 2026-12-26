"""Tests for the unified deliver_mirror pipeline."""

from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient as SdkWebClient

from core.models import (
    BotSettings,
    MirrorDirection,
    MirrorEvent,
    MirrorFilesStatus,
    MirrorTextStatus,
    Request,
    RequestStatus,
    Team,
)
from core.services import mirror_pipeline
from core.tasks import deliver_mirror

pytestmark = pytest.mark.django_db


def _team():
    return Team.objects.create(trigger="qa", internal_channel_id="C_INT", created_by="t")


def _request(team):
    return Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        author_name="Тест Автор",
        question_text="q",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )


def test_fetch_canonical_message_from_replies():
    client = SdkWebClient(token="xoxb-test")
    client.conversations_replies = MagicMock(  # type: ignore[method-assign]
        return_value={"messages": [{"ts": "100.1", "text": "hi", "user": "U1"}]}
    )
    msg = mirror_pipeline.fetch_canonical_message(
        client, channel_id="C_SRC", thread_ts="100.0", message_ts="100.1"
    )
    assert msg is not None
    assert msg["text"] == "hi"


@patch("core.services.ops_notify.notify_mirror_failure")
def test_deliver_mirror_text_failure_alerts_after_retries(mock_alert):
    team = _team()
    req = _request(team)
    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id="C_INT",
        text_status=MirrorTextStatus.PENDING,
        files_status=MirrorFilesStatus.SKIPPED,
        text_attempts=mirror_pipeline.MIRROR_DELIVER_MAX_ATTEMPTS - 1,
    )
    client = SdkWebClient(token="xoxb-test")
    client.conversations_replies = MagicMock(  # type: ignore[method-assign]
        return_value={"messages": [{"ts": "100.1", "text": "x", "user": "U1"}]}
    )
    client.chat_postMessage = MagicMock(  # type: ignore[method-assign]
        side_effect=SlackApiError("err", {"error": "channel_not_found"})
    )

    mirror_pipeline.run_deliver_mirror(mev.id, client)

    mev.refresh_from_db()
    assert mev.text_status == MirrorTextStatus.FAILED
    mock_alert.assert_called_once()


@patch("core.services.mirror_pipeline.schedule_deliver_mirror")
def test_mirror_message_to_internal_schedules_celery(mock_schedule, settings):
    settings.MIRROR_DELIVER_SYNC = False
    team = _team()
    req = _request(team)
    event = {"ts": "100.2", "channel": "C_SRC", "thread_ts": "100.0", "text": "t", "user": "U1"}
    client = MagicMock()

    mirror_pipeline.mirror_message_to_internal(req, event, client)

    assert MirrorEvent.objects.filter(request=req, src_ts="100.2").exists()
    mock_schedule.assert_called_once_with(MirrorEvent.objects.get(src_ts="100.2").id, client=client)


@patch("core.services.mirror_pipeline._notify_mirror_schedule_failure")
@patch("core.tasks.deliver_mirror.apply_async", side_effect=ImportError("celery broken"))
def test_schedule_deliver_mirror_failure_alerts(mock_apply, mock_notify, settings):
    settings.MIRROR_DELIVER_SYNC = False
    team = _team()
    req = _request(team)
    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.3",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id="C_INT",
        text_status=MirrorTextStatus.PENDING,
        files_status=MirrorFilesStatus.PENDING,
    )

    mirror_pipeline.schedule_deliver_mirror(mev.id, client=MagicMock())

    mock_notify.assert_called_once()
    assert mock_notify.call_args[0][0] == mev.id
    assert "celery broken" in mock_notify.call_args[0][1]


def test_celery_deliver_mirror_task():
    with patch("core.services.mirror_pipeline.run_deliver_mirror") as mock_run:
        deliver_mirror(99)
        mock_run.assert_called_once()
        assert mock_run.call_args[0][0] == 99
        assert mock_run.call_args.kwargs.get("event_fallback") is None


def test_deliver_mirror_unexpected_exception_alerts_and_reraises():
    """An unexpected (non-SlackApiError) exception during real delivery sends
    an ops alert and propagates. Under acks_late the task isn't redelivered,
    so without this alert the mirror would silently get stuck in PENDING."""
    bs = BotSettings.load()
    bs.ops_alerts_enabled = True
    bs.ops_alert_channel_id = "C_OPS"
    bs.save()

    team = _team()
    req = _request(team)
    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.9",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id="C_INT",
        text_status=MirrorTextStatus.PENDING,
        files_status=MirrorFilesStatus.PENDING,
    )

    mock_slack = MagicMock()
    with (
        patch("core.tasks.slack_client", mock_slack),
        patch(
            "core.services.mirror_pipeline.run_deliver_mirror",
            side_effect=ValueError("boom"),
        ),
    ):
        with pytest.raises(ValueError, match="boom"):
            deliver_mirror(mev.id)

    # The ops alert went to the ops channel flagged as an unexpected failure.
    mock_slack.chat_postMessage.assert_called_once()
    kwargs = mock_slack.chat_postMessage.call_args.kwargs
    assert kwargs["channel"] == "C_OPS"
    assert "непредвиденный сбой доставки зеркала" in kwargs["text"]
    assert f"`{mev.id}`" in kwargs["text"]


def _crash_mev(team, req, src_ts="100.5"):
    return MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts=src_ts,
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id="C_INT",
        text_status=MirrorTextStatus.PENDING,
        files_status=MirrorFilesStatus.PENDING,
    )


def _enable_ops_alerts(channel="C_OPS"):
    bs = BotSettings.load()
    bs.ops_alerts_enabled = True
    bs.ops_alert_channel_id = channel
    bs.save()


def test_mirror_crash_alert_deduped_per_mev():
    """Repeating a crash for the same mev (an acks_late redelivery) doesn't
    spam — dedup by the mirror_crash:{id} key."""
    from core.services.ops_notify import notify_mirror_unexpected_failure

    _enable_ops_alerts()
    team, req = _team_with_req()
    mev = _crash_mev(team, req)
    client = MagicMock()

    assert notify_mirror_unexpected_failure(client, mev.id, "boom") is True
    assert notify_mirror_unexpected_failure(client, mev.id, "boom again") is False
    client.chat_postMessage.assert_called_once()


def test_mirror_crash_fires_even_after_mirror_fail():
    """A crash surfaces even if a regular delivery alert (mirror_fail:*)
    already went out for this mev — the keys are different, as promised in
    the function's docstring."""
    from core.services.ops_notify import mark_alert_sent, notify_mirror_unexpected_failure

    _enable_ops_alerts()
    team, req = _team_with_req()
    mev = _crash_mev(team, req)
    mark_alert_sent(f"mirror_fail:{mev.id}")  # a regular delivery alert already went out
    client = MagicMock()

    assert notify_mirror_unexpected_failure(client, mev.id, "boom") is True
    client.chat_postMessage.assert_called_once()


def test_mirror_crash_noop_when_alerts_disabled():
    from core.services.ops_notify import notify_mirror_unexpected_failure

    bs = BotSettings.load()
    bs.ops_alerts_enabled = False
    bs.ops_alert_channel_id = "C_OPS"
    bs.save()
    team, req = _team_with_req()
    mev = _crash_mev(team, req)
    client = MagicMock()

    assert notify_mirror_unexpected_failure(client, mev.id, "boom") is False
    client.chat_postMessage.assert_not_called()


def test_mirror_crash_noop_when_no_channel():
    from core.services.ops_notify import notify_mirror_unexpected_failure

    _enable_ops_alerts(channel="")
    team, req = _team_with_req()
    mev = _crash_mev(team, req)
    client = MagicMock()

    assert notify_mirror_unexpected_failure(client, mev.id, "boom") is False
    client.chat_postMessage.assert_not_called()


def _team_with_req():
    team = _team()
    return team, _request(team)


def test_files_fallback_note_escapes_channel_broadcast_in_filename():
    team, req = _team_with_req()
    client = MagicMock()
    files = [
        {
            "id": "F1",
            "name": "x> <!channel> <y.png",
            "permalink": "https://files.slack.com/F1",
        }
    ]

    mirror_pipeline._post_files_fallback_note(client, req, files, pending=["F1"])

    client.chat_postMessage.assert_called_once()
    text = client.chat_postMessage.call_args.kwargs["text"]
    assert "<!channel>" not in text
    assert "&lt;!channel&gt;" in text
    # The link to the original still works, just with a neutralized filename.
    assert "https://files.slack.com/F1" in text


def test_files_fallback_note_leaves_plain_filename_untouched():
    team, req = _team_with_req()
    client = MagicMock()
    files = [
        {"id": "F1", "name": "report.pdf", "permalink": "https://files.slack.com/F1"}
    ]

    mirror_pipeline._post_files_fallback_note(client, req, files, pending=["F1"])

    text = client.chat_postMessage.call_args.kwargs["text"]
    assert "<https://files.slack.com/F1|report.pdf>" in text
