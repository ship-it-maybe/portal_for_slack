"""Per-recipient SLA delivery and fair, durable queue traversal."""

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.utils import timezone
from freezegun import freeze_time
from slack_sdk.errors import SlackApiError, SlackRequestError
from slack_sdk.web.slack_response import SlackResponse

from core.models import Request, SLANotificationReceipt, Team
from core.services import sla_notifications
from core.tasks import sla_tick

pytestmark = pytest.mark.django_db


def request(team=None, **kwargs):
    team = team or Team.objects.create(trigger="alerts", internal_channel_id="C_TEAM", created_by="test")
    values = dict(
        team=team, internal_channel_id=team.internal_channel_id, internal_thread_ts="100.000001",
        source_channel_id="C_SOURCE", source_root_ts="200.000001", source_invocation_ts="200.000001",
        author_user_id="U_AUTHOR", question_text="Question", sla_deadline=timezone.now() - timedelta(hours=1),
    )
    values.update(kwargs)
    return Request.objects.create(**values)


def rejection(code="ratelimited", status=429, retry_after="120"):
    return SlackApiError("declined", SlackResponse(
        client=None, http_verb="POST", api_url="https://invalid.test", req_args={},
        data={"ok": False, "error": code}, headers={"Retry-After": retry_after}, status_code=status,
    ))


@freeze_time("2026-04-20 12:00:00")
def test_successful_team_is_not_repeated_when_author_retries(monkeypatch):
    req = request()
    client = MagicMock()
    client.chat_postMessage.side_effect = [{"ok": True, "ts": "300.000001"}, rejection(),
                                          {"ok": True, "ts": "300.000002"}]
    monkeypatch.setattr("core.tasks.slack_client", client)
    sla_tick()
    req.refresh_from_db()
    assert req.sla_breach_notified_at is None
    sla_tick()
    assert client.chat_postMessage.call_count == 2
    with freeze_time("2026-04-20 12:02:00"):
        sla_tick()
    req.refresh_from_db()
    assert req.sla_breach_notified_at is not None
    assert [call.kwargs["channel"] for call in client.chat_postMessage.call_args_list] == [
        "C_TEAM", "C_SOURCE", "C_SOURCE",
    ]


@freeze_time("2026-04-20 12:00:00")
def test_bounded_scan_advances_past_off_hours_and_wraps(monkeypatch):
    off = Team.objects.create(trigger="off", internal_channel_id="C_OFF", duty_tz="Asia/Tokyo", created_by="test")
    first = request(off, source_root_ts="1.000001")
    request(off, source_root_ts="2.000001")
    last = request(source_root_ts="3.000001")
    client = MagicMock()
    client.chat_postMessage.return_value = {"ok": True, "ts": "300.000001"}
    monkeypatch.setattr("core.tasks.slack_client", client)
    monkeypatch.setattr("core.tasks.SLA_TICK_BATCH", 2)
    sla_tick()
    assert not client.chat_postMessage.called
    sla_tick()
    last.refresh_from_db()
    assert last.sla_breach_notified_at
    off.duty_tz = "UTC"
    off.save()
    sla_tick()
    first.refresh_from_db()
    assert first.sla_breach_notified_at


@pytest.mark.parametrize("failed", [{"C_TEAM"}, {"C_SOURCE"}, {"C_TEAM", "C_SOURCE"}])
@freeze_time("2026-04-20 12:00:00")
def test_declined_destinations_retry_independently(monkeypatch, failed):
    req = request()
    client = MagicMock()
    attempts = []

    def send(**kwargs):
        channel = kwargs["channel"]
        attempts.append(channel)
        if channel in failed and attempts.count(channel) == 1:
            raise rejection(retry_after="180")
        return {"ok": True, "ts": "300.000001"}

    client.chat_postMessage.side_effect = send
    monkeypatch.setattr("core.tasks.slack_client", client)
    sla_tick()
    sla_tick()
    assert len(attempts) == 2
    with freeze_time("2026-04-20 12:02:59"):
        sla_tick()
    assert len(attempts) == 2
    with freeze_time("2026-04-20 12:03:00"):
        sla_tick()
        sla_tick()
    req.refresh_from_db()
    assert req.sla_breach_notified_at
    for channel in ("C_TEAM", "C_SOURCE"):
        assert attempts.count(channel) == (2 if channel in failed else 1)


@freeze_time("2026-04-20 12:00:00")
def test_permanent_decline_is_visible_and_requires_explicit_recovery(monkeypatch):
    from core.services.ops_notify import collect_health_issues

    req = request()
    client = MagicMock()
    client.chat_postMessage.side_effect = rejection("channel_not_found", 200)
    monkeypatch.setattr("core.tasks.slack_client", client)
    sla_tick()
    sla_tick()
    assert client.chat_postMessage.call_count == 2
    req.refresh_from_db()
    assert req.sla_breach_notified_at is None
    receipt = req.sla_notifications.get(recipient="team")
    assert receipt.status == "failed"
    issues = collect_health_issues()
    issue = next(issue for issue in issues if issue.key == "sla_delivery_declined")
    assert issue.count == 2 and f"receipt {receipt.pk}" in issue.message
    assert sla_notifications.retry_declined_notification(receipt.pk)
    client.chat_postMessage.side_effect = None
    client.chat_postMessage.return_value = {"ok": True, "ts": "300.000001"}
    sla_tick()
    assert client.chat_postMessage.call_count == 3
    assert not sla_notifications.retry_declined_notification(receipt.pk)


@pytest.mark.parametrize("result", [TimeoutError("lost response"), {"ok": True},
                                         rejection("internal_error", 500)])
@freeze_time("2026-04-20 12:00:00")
def test_unknown_outcome_is_never_blindly_resent(monkeypatch, result):
    req = request()
    client = MagicMock()
    client.chat_postMessage.side_effect = [result, {"ok": True, "ts": "300.000002"}]
    client.auth_test.return_value = {"bot_id": "B_PORTAL"}
    client.conversations_replies.return_value = {"messages": []}
    monkeypatch.setattr("core.tasks.slack_client", client)
    sla_tick()
    receipt = req.sla_notifications.get(recipient="team")
    assert receipt.status == "uncertain"
    assert not sla_notifications.retry_declined_notification(receipt.pk)
    with freeze_time("2026-04-20 12:10:00"):
        sla_tick()
    assert client.chat_postMessage.call_count == 2
    receipt.refresh_from_db()
    assert receipt.status == "uncertain"
    assert client.conversations_replies.called


@freeze_time("2026-04-20 12:00:00")
def test_timeout_after_acceptance_is_reconciled_by_bot_metadata(monkeypatch):
    req = request()
    client = MagicMock()
    accepted = []

    def send(**kwargs):
        accepted.append({"ts": f"300.00000{len(accepted) + 1}", "bot_id": "B_PORTAL",
                         "thread_ts": kwargs["thread_ts"], "metadata": kwargs["metadata"]})
        if kwargs["channel"] == "C_TEAM":
            raise TimeoutError("response lost")
        return {"ok": True, "ts": "300.000002"}

    client.chat_postMessage.side_effect = send
    client.auth_test.return_value = {"bot_id": "B_PORTAL"}
    client.conversations_replies.return_value = {"messages": accepted}
    monkeypatch.setattr("core.tasks.slack_client", client)
    sla_tick()
    with freeze_time("2026-04-20 12:10:00"):
        sla_tick()
        sla_tick()
    assert client.chat_postMessage.call_count == 2
    req.refresh_from_db()
    assert req.sla_breach_notified_at
    assert req.sla_notifications.get(recipient="team").message_ts == "300.000001"


@freeze_time("2026-04-20 12:00:00")
def test_crash_after_slack_acceptance_reconciles_stale_in_flight(monkeypatch):
    from core.services.ops_notify import collect_health_issues

    req = request()
    client = MagicMock()
    accepted = []

    def crash(**kwargs):
        accepted.append({"ts": "300.000001", "bot_id": "B_PORTAL", "thread_ts": kwargs["thread_ts"],
                         "metadata": kwargs["metadata"]})
        raise SystemExit("worker stopped")

    client.chat_postMessage.side_effect = crash
    monkeypatch.setattr("core.tasks.slack_client", client)
    with pytest.raises(SystemExit):
        sla_tick()
    assert req.sla_notifications.get(recipient="team").status == "sending"
    client.chat_postMessage.side_effect = None
    client.chat_postMessage.return_value = {"ok": True, "ts": "300.000002"}
    client.auth_test.return_value = {"bot_id": "B_PORTAL"}
    client.conversations_replies.return_value = {"messages": accepted}
    with freeze_time("2026-04-20 12:06:00"):
        assert any(issue.key == "sla_delivery_unconfirmed" for issue in collect_health_issues())
        sla_tick()
    assert client.chat_postMessage.call_count == 2
    req.refresh_from_db()
    assert req.sla_breach_notified_at


@freeze_time("2026-04-20 12:00:00")
def test_handover_and_reopen_keep_receipts_scoped_to_period(monkeypatch):
    req = request(resolution_workflow=True, assignee_user_id="U_OLD")
    client = MagicMock()
    client.chat_postMessage.side_effect = [{"ok": True, "ts": "300.000001"}, rejection()]
    monkeypatch.setattr("core.tasks.slack_client", client)
    sla_tick()
    req.assignee_user_id = "U_NEW"
    req.save(update_fields=["assignee_user_id"])
    client.chat_postMessage.side_effect = None
    client.chat_postMessage.return_value = {"ok": True, "ts": "300.000002"}
    with freeze_time("2026-04-20 12:02:00"):
        sla_tick()
    assert client.chat_postMessage.call_count == 3
    req.refresh_from_db()
    req.work_period = 2
    req.sla_breach_notified_at = None
    req.save(update_fields=["work_period", "sla_breach_notified_at"])
    sla_tick()
    sla_tick()
    assert client.chat_postMessage.call_count == 5
    assert req.sla_notifications.count() == 4


@pytest.mark.parametrize("change", [dict(internal_thread_ts=""), dict(internal_channel_id=""),
                                    dict(internal_thread_ts="not-a-timestamp")])
@freeze_time("2026-04-20 12:00:00")
def test_unconfirmed_address_never_notifies_either_destination(monkeypatch, change):
    req = request()
    # Existing rows can predate the automatic channel snapshot on insert.
    Request.objects.filter(pk=req.pk).update(**change)
    client = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", client)
    sla_tick()
    assert not client.chat_postMessage.called
    assert not req.sla_notifications.exists()


@pytest.mark.parametrize("single_channel", [True, False])
@freeze_time("2026-04-20 12:00:00")
def test_legacy_marked_request_stays_quiet_and_single_thread_has_one_recipient(monkeypatch, single_channel):
    team = Team.objects.create(trigger="legacy", internal_channel_id="C_TEAM", created_by="test")
    request(team, sla_breach_notified_at=timezone.now())
    shared = request(team, single_channel=single_channel, source_channel_id="C_TEAM", source_root_ts="100.000001")
    client = MagicMock()
    client.chat_postMessage.return_value = {"ok": True, "ts": "300.000001"}
    monkeypatch.setattr("core.tasks.slack_client", client)
    sla_tick()
    sla_tick()
    assert client.chat_postMessage.call_count == 1
    assert shared.sla_notifications.count() == 1


@freeze_time("2026-04-20 12:00:00")
def test_stale_period_cannot_send_after_claim(monkeypatch):
    req = request()
    original = sla_notifications._claim

    def claim(*args):
        result = original(*args)
        Request.objects.filter(pk=req.pk).update(work_period=2)
        return result

    monkeypatch.setattr(sla_notifications, "_claim", claim)
    client = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", client)
    sla_tick()
    assert not client.chat_postMessage.called


@pytest.mark.django_db(transaction=True)
@freeze_time("2026-04-20 12:00:00")
def test_overlapping_tasks_do_not_duplicate_a_destination(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.db import close_old_connections

    req = request()
    entered, release = Event(), Event()
    client = MagicMock()

    def send(**kwargs):
        if kwargs["channel"] == "C_TEAM":
            entered.set()
            assert release.wait(timeout=10)
        return {"ok": True, "ts": "300.000001"}

    def tick():
        close_old_connections()
        try:
            sla_tick()
        finally:
            close_old_connections()

    client.chat_postMessage.side_effect = send
    monkeypatch.setattr("core.tasks.slack_client", client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(tick)
        assert entered.wait(timeout=10)
        second = pool.submit(tick)
        release.set()
        first.result(timeout=15)
        second.result(timeout=15)
    assert client.chat_postMessage.call_count == 2
    assert SLANotificationReceipt.objects.filter(request=req, status="sent").count() == 2


def test_retry_after_starts_when_decline_is_received(monkeypatch):
    with freeze_time("2026-04-20 12:00:00") as clock:
        req = request()
        client = MagicMock()

        def slow_decline(**kwargs):
            clock.tick(30)
            raise rejection()

        client.chat_postMessage.side_effect = slow_decline
        monkeypatch.setattr("core.tasks.slack_client", client)
        sla_tick()
        receipt = req.sla_notifications.get(recipient="team")
        assert receipt.next_attempt_at.isoformat() == "2026-04-20T12:02:30+00:00"


@freeze_time("2026-04-20 12:00:00")
def test_changed_deadline_cannot_be_confirmed_by_old_receipts(monkeypatch):
    from core.services.ops_notify import collect_health_issues

    req = request()
    for recipient, (channel, thread) in sla_notifications.destinations(req).items():
        SLANotificationReceipt.objects.create(
            request=req, work_period=1, recipient=recipient, channel_id=channel, thread_ts=thread,
            deadline=req.sla_deadline - timedelta(hours=1), status="sent", message_ts="300.000001",
        )
    client = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", client)
    sla_tick()
    req.refresh_from_db()
    assert req.sla_breach_notified_at is None
    assert not client.chat_postMessage.called
    assert any(issue.key == "sla_delivery_stale" for issue in collect_health_issues())


@pytest.mark.parametrize("failure", [SlackRequestError("transport failed"), TimeoutError(), OSError()])
def test_ops_transport_failure_does_not_interrupt_primary_delivery_handling(failure):
    from core.services.ops_notify import send_ops_slack_message

    client = MagicMock()
    client.chat_postMessage.side_effect = failure
    assert send_ops_slack_message(client, "C_OPS", "Operational alert") is False


@pytest.mark.parametrize("size", [0, 1, 2001])
@freeze_time("2026-04-20 12:00:00")
def test_real_scan_limit_and_query_cost(monkeypatch, size):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from freezegun.api import real_perf_counter

    last = None
    if size > 1:
        off = Team.objects.create(trigger="off", internal_channel_id="C_OFF", duty_tz="Asia/Tokyo", created_by="test")
        Request.objects.bulk_create([
            Request(
                team=off, internal_channel_id="C_OFF", internal_thread_ts="100.000001",
                source_channel_id="C_SOURCE", source_root_ts=f"{i}.000001", source_invocation_ts=f"{i}.000001",
                author_user_id="U_AUTHOR", question_text="Question", sla_deadline=timezone.now() - timedelta(hours=1),
            ) for i in range(size - 1)
        ])
    if size:
        last = request(source_root_ts="9999.000001")
    client = MagicMock()
    client.chat_postMessage.return_value = {"ok": True, "ts": "300.000001"}
    monkeypatch.setattr("core.tasks.slack_client", client)
    for tick in range(3):
        start = real_perf_counter()
        with CaptureQueriesContext(connection) as queries:
            sla_tick()
        print(f"SLA scan size={size} tick={tick + 1} queries={len(queries)} elapsed_ms="
              f"{(real_perf_counter() - start) * 1000:.1f}")
        assert len(queries) < 80
        if size == 2001 and tick == 0:
            assert not client.chat_postMessage.called
        if last and tick >= 1:
            last.refresh_from_db()
            assert last.sla_breach_notified_at
    assert client.chat_postMessage.call_count == (2 if size else 0)
