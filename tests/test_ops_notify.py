"""Operational notifications for health checks, digests, and Slack delivery."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.core.cache import cache
from django.utils import timezone
from slack_sdk.errors import SlackApiError

from core.models import (
    BotSettings,
    MirrorEvent,
    MirrorFilesStatus,
    MirrorTextStatus,
    Request,
    RequestStatus,
    Team,
)
from core.services import ops_notify

pytestmark = pytest.mark.django_db


def _team(trigger="ops"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_{trigger}", is_active=True, created_by="t"
    )


_TS = [0]


def _request(team, **kw):
    _TS[0] += 1
    ts = f"{_TS[0]}.0"
    defaults = dict(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts=ts,
        source_invocation_ts=ts,
        author_user_id="U1",
        question_text="q",
        status=RequestStatus.OPEN,
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def test_collect_health_redis_noauth():
    """Report Redis authentication failures as a distinct, explicit operational alert."""
    import redis

    with patch.object(
        ops_notify,
        "redis_auth_error",
        return_value=redis.exceptions.AuthenticationError("NOAUTH Authentication required."),
    ):
        issues = {i.key: i for i in ops_notify.collect_health_issues()}
    assert "redis_noauth" in issues
    assert "AUTH" in issues["redis_noauth"].message
    # Do not duplicate the same failure as an ordinary redis_down alert.
    assert "redis_down" not in issues


def test_collect_health_redis_plain_connection_error_not_noauth():
    """A normal Redis ConnectionError reports redis_down rather than redis_noauth."""
    with (
        patch.object(ops_notify, "redis_auth_error", return_value=None),
        patch.object(ops_notify, "check_redis", return_value=False),
    ):
        issues = {i.key: i for i in ops_notify.collect_health_issues()}
    assert "redis_down" in issues
    assert "redis_noauth" not in issues


def test_collect_health_redis_ok_no_alerts():
    """A healthy Redis connection reports neither redis_noauth nor redis_down."""
    with (
        patch.object(ops_notify, "redis_auth_error", return_value=None),
        patch.object(ops_notify, "check_redis", return_value=True),
    ):
        issues = {i.key: i for i in ops_notify.collect_health_issues()}
    assert "redis_noauth" not in issues
    assert "redis_down" not in issues


def test_collect_health_orphan_mirror():
    team = _team()
    req = _request(team, internal_thread_ts="2.0")
    MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="1.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
    )
    MirrorEvent.objects.filter(pk=MirrorEvent.objects.first().pk).update(
        created_at=timezone.now() - timedelta(minutes=15)
    )
    keys = {i.key for i in ops_notify.collect_health_issues()}
    assert "orphan_mirror" in keys


def test_collect_health_orphan_mirror_excludes_failed():
    """Exclude terminal FAILED mirror events from orphan detection.

    A dedicated alert already covered retry failure. orphan_mirror includes only
    unreported pending events without a destination timestamp.
    """
    team = _team()
    req = _request(team, internal_thread_ts="2.0")
    failed_mev = MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="1.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.FAILED,
    )
    MirrorEvent.objects.filter(pk=failed_mev.pk).update(
        created_at=timezone.now() - timedelta(minutes=15)
    )
    issues = {i.key: i for i in ops_notify.collect_health_issues()}
    assert "orphan_mirror" not in issues

    # A genuinely stuck PENDING mirror must still be reported.
    pending_mev = MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="1.2",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.PENDING,
    )
    MirrorEvent.objects.filter(pk=pending_mev.pk).update(
        created_at=timezone.now() - timedelta(minutes=15)
    )
    issues = {i.key: i for i in ops_notify.collect_health_issues()}
    assert "orphan_mirror" in issues
    assert issues["orphan_mirror"].count == 1


def test_collect_health_sla_stuck():
    team = _team()
    _request(
        team,
        sla_deadline=timezone.now() - timedelta(hours=3),
        sla_breach_notified_at=None,
    )
    # Pin the working-hours question so the detector is deterministic. It is
    # asked per team now, with the same call sla_tick makes — see
    # tests/test_sla_stuck_detector_scope.py for why the team matters.
    with patch.object(ops_notify, "is_sla_breach_effective", return_value=True):
        keys = {i.key for i in ops_notify.collect_health_issues()}
    assert "sla_tick_stuck" in keys


def test_collect_health_sla_stuck_suppressed_off_hours():
    """Suppress sla_tick_stuck outside working hours, when overdue but unnotified requests are expected."""
    team = _team()
    _request(
        team,
        sla_deadline=timezone.now() - timedelta(hours=3),
        sla_breach_notified_at=None,
    )
    with patch.object(ops_notify, "is_sla_breach_effective", return_value=False):
        keys = {i.key for i in ops_notify.collect_health_issues()}
    assert "sla_tick_stuck" not in keys


def test_collect_health_mirror_files_failed_recent():
    team = _team()
    req = _request(team, internal_thread_ts="2.0")
    MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="1.1",
        dst_ts="2.1",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        files_status=MirrorFilesStatus.FAILED,
        files_error="missing_scope",
    )
    keys = {i.key for i in ops_notify.collect_health_issues()}
    assert "mirror_files_failed" in keys


def test_collect_health_mirror_files_failed_stale_excluded():
    """Stale FAILED file mirrors must not wake hourly health after their incident alert."""
    team = _team()
    req = _request(team, internal_thread_ts="2.0")
    mev = MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="1.1",
        dst_ts="2.1",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        files_status=MirrorFilesStatus.FAILED,
        files_error="missing_scope",
    )
    MirrorEvent.objects.filter(pk=mev.pk).update(
        created_at=timezone.now() - timedelta(hours=ops_notify.MIRROR_FILES_FAILED_HOURS + 1)
    )
    keys = {i.key for i in ops_notify.collect_health_issues()}
    assert "mirror_files_failed" not in keys


def test_collect_health_mirror_files_failed_closed_request_excluded():
    """A FAILED file mirror on a closed request is historical, not an hourly health issue."""
    team = _team()
    req = _request(
        team,
        internal_thread_ts="2.0",
        status=RequestStatus.CLOSED,
        closed_at=timezone.now(),
    )
    MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="1.1",
        dst_ts="2.1",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        files_status=MirrorFilesStatus.FAILED,
        files_error="missing_scope",
    )
    keys = {i.key for i in ops_notify.collect_health_issues()}
    assert "mirror_files_failed" not in keys


def test_build_weekly_digest_includes_counts():
    team = _team()
    _request(team, status=RequestStatus.CLOSED, closed_at=timezone.now())
    text = ops_notify.build_weekly_digest_text()
    assert "сводка за 7" in text.lower() or "сводка за 7" in text
    assert "1" in text


def test_build_weekly_digest_period_and_snapshot_reconcile():
    """Period and current-snapshot counts reconcile open, answered, and closed states independently."""
    team = _team("helpdesk")
    now = timezone.now()
    _request(team, status=RequestStatus.CLOSED, closed_at=now, answered_at=now)
    _request(team, status=RequestStatus.CLOSED, closed_at=now, answered_at=now)
    _request(team, status=RequestStatus.ANSWERED, answered_at=now)
    _request(team, status=RequestStatus.ANSWERED, answered_at=now)
    _request(team, status=RequestStatus.ANSWERED, answered_at=now)

    text = ops_notify.build_weekly_digest_text(now=now)

    assert "Создано за период: *5*" in text
    assert "открыто: *0*, отвечено: *3*, закрыто: *2*)" in text
    assert "Сейчас в системе (всего): *5*" in text
    assert "`helpdesk`: 5 (открыто 0, отвечено 3, закрыто 2)" in text
    assert "open сейчас" not in text


def test_build_weekly_digest_old_requests_outside_period_not_in_period_line():
    """Requests older than seven days appear only in the current snapshot, not the period totals."""
    team = _team()
    now = timezone.now()
    old = _request(team, status=RequestStatus.OPEN)
    Request.objects.filter(pk=old.pk).update(
        created_at=now - timedelta(days=30),
    )
    _request(team, status=RequestStatus.CLOSED, closed_at=now)

    text = ops_notify.build_weekly_digest_text(now=now)

    assert "Создано за период: *1*" in text
    assert "Сейчас в системе (всего): *2*" in text
    assert "открыто: *1*, отвечено: *0*, закрыто: *1*)" in text.split("Сейчас")[1]


def test_build_weekly_digest_snapshot_excludes_requests_older_than_window():
    """Limit the current-system snapshot to SNAPSHOT_WINDOW_DAYS rather than all history.

    This keeps the query bounded as the request table grows."""
    team = _team()
    now = timezone.now()
    ancient = _request(team, status=RequestStatus.OPEN)
    Request.objects.filter(pk=ancient.pk).update(
        created_at=now - timedelta(days=ops_notify.SNAPSHOT_WINDOW_DAYS + 5),
    )
    _request(team, status=RequestStatus.CLOSED, closed_at=now)

    text = ops_notify.build_weekly_digest_text(now=now)

    # Only the fresh request created today belongs in the snapshot; exclude the
    # request outside the rolling window.
    assert "Сейчас в системе (всего): *1*" in text


def test_health_alert_dedup():
    cache.clear()
    # should_send_alert only checks eligibility; repeated checks remain eligible
    # until mark_alert_sent is called.
    assert ops_notify.should_send_alert("test_key") is True
    assert ops_notify.should_send_alert("test_key") is True
    ops_notify.mark_alert_sent("test_key")
    assert ops_notify.should_send_alert("test_key") is False


@patch("core.services.ops_notify.ops_alerts_enabled", return_value=True)
@patch("core.services.ops_notify.get_ops_alert_channel_id", return_value="C_OPS")
def test_failed_send_does_not_suppress_next_alert(mock_channel, mock_enabled):
    """A failed delivery must not suppress the next alert for the deduplication interval."""
    team = _team()
    req = _request(team, internal_thread_ts="2.0")
    MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="1.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
    )
    MirrorEvent.objects.all().update(created_at=timezone.now() - timedelta(minutes=20))
    cache.clear()

    client = MagicMock()
    client.chat_postMessage.side_effect = SlackApiError("boom", {"error": "boom"})
    assert ops_notify.run_health_notifications(client) == 0

    # A failed send does not mark the key, so the next successful send proceeds.
    client = MagicMock()
    assert ops_notify.run_health_notifications(client) == 1


@patch("core.services.ops_notify.ops_alerts_enabled", return_value=True)
@patch("core.services.ops_notify.get_ops_alert_channel_id", return_value="C_OPS")
def test_run_health_sends_per_issue(mock_channel, mock_enabled):
    team = _team()
    req = _request(team, internal_thread_ts="2.0")
    MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="1.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
    )
    MirrorEvent.objects.all().update(created_at=timezone.now() - timedelta(minutes=20))
    cache.clear()

    client = MagicMock()
    sent = ops_notify.run_health_notifications(client)
    assert sent == 1
    client.chat_postMessage.assert_called_once()
    assert client.chat_postMessage.call_args.kwargs["channel"] == "C_OPS"


@patch("core.services.ops_notify.ops_digest_enabled", return_value=True)
@patch("core.services.ops_notify.get_ops_alert_channel_id", return_value="C_OPS")
def test_run_weekly_digest(mock_channel, mock_enabled):
    _team()
    client = MagicMock()
    assert ops_notify.run_weekly_digest(client) is True
    client.chat_postMessage.assert_called_once()
    assert "сводка" in client.chat_postMessage.call_args.kwargs["text"].lower()


def test_disabled_skips_send():
    client = MagicMock()
    with patch("core.services.ops_notify.ops_alerts_enabled", return_value=False):
        assert ops_notify.run_health_notifications(client) == 0
    client.chat_postMessage.assert_not_called()


def test_botsettings_channel_fallback(monkeypatch):
    bs = BotSettings.load()
    bs.ops_alert_channel_id = "C_FROM_DB"
    bs.save(update_fields=["ops_alert_channel_id"])
    monkeypatch.delenv("OPS_ALERT_CHANNEL_ID", raising=False)
    assert ops_notify.get_ops_alert_channel_id() == "C_FROM_DB"


def test_mirror_failure_alert_includes_thread_permalinks():
    team = _team("mirror")
    req = _request(
        team,
        source_channel_id="C_CLIENT",
        source_root_ts="100.0",
        source_invocation_ts="100.5",
        internal_thread_ts="200.0",
    )
    mev = MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="100.8",
        dst_ts="200.8",
        src_channel_id="C_CLIENT",
        dst_channel_id=team.internal_channel_id,
        text_status="ok",
        files_status="failed",
        files_error="missing_scope",
    )
    text = ops_notify.build_mirror_failure_alert_text(mev, "missing_scope")

    assert "сообщение не доставлено" in text
    assert f"#{req.id}" in text
    assert f"MirrorEvent: `{mev.id}`" in text
    assert "https://slack.com/archives/C_CLIENT/p1005?thread_ts=100.0" in text
    assert f"https://slack.com/archives/{team.internal_channel_id}/p2000?thread_ts=200.0" in text
    assert "зеркало вложений" in text
    assert "missing_scope" in text


@patch("core.services.ops_notify.ops_alerts_enabled", return_value=True)
@patch("core.services.ops_notify.get_ops_alert_channel_id", return_value="C_OPS")
def test_notify_delivery_failure_answer(mock_channel, mock_enabled):
    team = _team()
    req = _request(team, internal_thread_ts="200.0")
    cache.clear()
    client = MagicMock()

    ok = ops_notify.notify_delivery_failure(
        client, req, "channel_not_found", kind="answer"
    )
    assert ok is True
    posted = client.chat_postMessage.call_args.kwargs["text"]
    assert "ответ в исходный тред" in posted
    assert "channel_not_found" in posted
    assert "https://slack.com/archives/C_SRC" in posted
    assert client.chat_postMessage.call_args.kwargs["channel"] == "C_OPS"


@patch("core.services.ops_notify.ops_alerts_enabled", return_value=True)
@patch("core.services.ops_notify.get_ops_alert_channel_id", return_value="C_OPS")
def test_notify_mirror_schedule_failure(mock_channel, mock_enabled):
    team = _team()
    req = _request(team, internal_thread_ts="200.0")
    mev = MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="1.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status="pending",
        text_attempts=0,
    )
    cache.clear()
    client = MagicMock()

    ok = ops_notify.notify_mirror_schedule_failure(client, mev.id, "ImportError: celery")
    assert ok is True
    posted = client.chat_postMessage.call_args.kwargs["text"]
    assert "постановка зеркала в очередь" in posted
    assert f"#{req.id}" in posted
    assert f"MirrorEvent: `{mev.id}`" in posted
    assert "ImportError: celery" in posted
    assert "https://slack.com/archives/C_SRC" in posted
    assert f"https://slack.com/archives/{team.internal_channel_id}/p2000?thread_ts=200.0" in posted


@patch("core.services.ops_notify.ops_alerts_enabled", return_value=True)
@patch("core.services.ops_notify.get_ops_alert_channel_id", return_value="C_OPS")
def test_notify_mirror_failure_dedup_per_event(mock_channel, mock_enabled):
    team = _team()
    req = _request(team, internal_thread_ts="200.0")
    mev = MirrorEvent.objects.create(
        request=req,
        direction="source_to_internal",
        src_ts="1.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
    )
    cache.clear()
    client = MagicMock()

    assert ops_notify.notify_mirror_failure(client, mev, "text: timeout") is True
    assert ops_notify.notify_mirror_failure(client, mev, "text: timeout again") is False
    assert client.chat_postMessage.call_count == 1
