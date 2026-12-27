"""Logs must expose the cause without requiring source-code or database access.

Each test reproduces a situation an operator investigates through `kubectl logs`.
The contract is not merely that a record exists: it must contain the request ID,
channel, team, Slack error code, or rejection reason needed to continue diagnosis.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from core.models import Request, RequestStatus, Team
from core.services.log_redact import pseudonymize

pytestmark = pytest.mark.django_db

APP_LOGGER = "support_comms"


@pytest.fixture
def app_logs(caplog):
    """Attach caplog explicitly because `support_comms` does not propagate.

    The application logger owns its handler and intentionally keeps INFO visible
    under `celery -l WARNING`; consequently caplog's root handler sees nothing.
    This fixture also protects future tests from relying on `caplog.at_level`.
    """
    app_logger = logging.getLogger(APP_LOGGER)
    previous = app_logger.level
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    caplog.set_level(logging.INFO)
    try:
        yield caplog
    finally:
        app_logger.removeHandler(caplog.handler)
        app_logger.setLevel(previous)


def _team(trigger="qa", **kw):
    defaults = dict(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )
    defaults.update(kw)
    return Team.objects.create(**defaults)


def _request(team, **kw):
    defaults = dict(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        question_text="q",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def _message_event(text, *, ts="100.2", channel="C_SRC"):
    return {
        "channel": channel,
        "channel_type": "channel",
        "ts": ts,
        "user": "U1",
        "text": text,
    }


def test_wrong_prefix_is_visible_at_info(app_logs):
    from bolt.handlers import trigger_message

    # `?` is a candidate only as an active team's override; otherwise the parser
    # rejects `?qa` before reaching the prefix check exercised here.
    _team(trigger="other", trigger_prefix="?")
    _team(trigger="qa")  # continues to inherit the global `!`

    trigger_message.handle_message(_message_event("?qa привет"), MagicMock())

    text = app_logs.text
    assert "prefix" in text, f"Missing reason in log {text!r}"
    assert "qa" in text


def test_inactive_team_logs_reason(app_logs):
    """An inactive team must be logged, not only reported ephemerally."""
    from bolt.handlers import trigger_message

    _team(trigger="qa", is_active=False)
    trigger_message.handle_message(_message_event("!qa привет"), MagicMock())

    assert "inactive" in app_logs.text
    assert "qa" in app_logs.text


def test_rate_limit_logs_reason_with_pseudonym(app_logs):
    """Rate limiting must be visible even though no request is created."""
    from bolt.handlers import trigger_message

    _team(trigger="qa")
    trigger_message.handle_message(
        _message_event("!qa раз", ts="100.1"), MagicMock()
    )
    trigger_message.handle_message(
        _message_event("!qa два", ts="100.2"), MagicMock()
    )
    for i in range(3, 40):
        trigger_message.handle_message(
            _message_event("!qa ещё", ts=f"100.{i}"), MagicMock()
        )

    assert "rate limit" in app_logs.text.lower()
    assert "U1" not in app_logs.text
    assert f"user={pseudonymize('U1')}" in app_logs.text
    assert "trigger=qa" in app_logs.text


def test_unknown_trigger_logs_event_without_free_text(app_logs):
    from bolt.handlers import trigger_message

    _team(trigger="qa")
    trigger_message.handle_message(_message_event("!nosuch привет"), MagicMock())

    assert "unknown trigger" in app_logs.text.lower()
    assert "nosuch" not in app_logs.text
    assert "привет" not in app_logs.text
    assert "event=trigger:C_SRC:100.2" in app_logs.text


def test_internal_card_post_failure_names_team_and_channel(app_logs):
    from bolt.handlers import create_request

    team = _team(trigger="qa")
    req = _request(team, internal_thread_ts="")

    create_request._log_internal_post_failure(req, team, "not_in_channel")

    text = app_logs.text
    assert "not_in_channel" in text
    assert team.internal_channel_id in text, f"Missing channel {text!r}"
    assert "qa" in text, f"Missing team {text!r}"
    assert f"#{req.id}" in text, f"Missing request ID {text!r}"


@pytest.mark.parametrize("kind", ["answer", "clarify"])
def test_source_delivery_failure_names_request_and_channel(app_logs, kind):
    """A source-post failure must identify the affected thread."""
    from bolt.handlers import answer

    team = _team(trigger="qa")
    req = _request(team)

    answer._log_source_delivery_failure(req, "channel_not_found", kind=kind)

    text = app_logs.text
    assert "channel_not_found" in text
    assert f"#{req.id}" in text, f"Missing request ID {text!r}"
    assert req.source_channel_id in text, f"Missing source channel {text!r}"
    assert req.source_root_ts in text, f"Missing thread timestamp {text!r}"
    assert kind in text


def test_mirror_text_terminal_failure_is_logged(app_logs):
    """A terminal text failure must be logged just like an attachment failure.

    An operations alert in Slack is not durable evidence when Slack itself is
    the failing dependency.
    """
    from core.models import MirrorDirection, MirrorEvent, MirrorTextStatus
    from core.services import mirror_pipeline

    team = _team(trigger="qa")
    req = _request(team)
    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.5",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.PENDING,
        text_attempts=mirror_pipeline.MIRROR_DELIVER_MAX_ATTEMPTS,
    )

    mirror_pipeline._handle_delivery_failure(
        mev, MagicMock(), phase="text", error="text: not_in_channel"
    )

    text = app_logs.text
    assert "not_in_channel" in text
    assert "FAILED" in text, f"Missing terminal text delivery failure {text!r}"
    assert f"id={mev.id}" in text, f"Missing delivery ID for correlation {text!r}"
    assert f"req={req.id}" in text


def test_mirror_transient_text_failure_keeps_the_slack_error(app_logs):
    """A transient text failure must retain the Slack error behind its retry."""
    from core.models import MirrorDirection, MirrorEvent, MirrorTextStatus
    from core.services import mirror_pipeline

    team = _team(trigger="qa")
    req = _request(team)
    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.6",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.PENDING,
        text_attempts=1,
    )

    mirror_pipeline._handle_delivery_failure(
        mev, MagicMock(), phase="text", error="text: ratelimited"
    )

    assert "ratelimited" in app_logs.text


def test_sla_tick_reports_its_outcome(app_logs):
    """A successful no-op SLA tick must be distinguishable from no execution."""
    from core.tasks import sla_tick

    sla_tick()

    assert "sla_tick" in app_logs.text, "Expected a log entry for this task."
    assert "notified=0" in app_logs.text


def test_auto_close_logs_every_closed_request(app_logs, monkeypatch):
    """Every automatic closure must be visible outside the database."""
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    from core.models import BotSettings
    from core.tasks import auto_close_tick

    settings_row = BotSettings.load()
    settings_row.auto_close_hours = 1
    settings_row.save()

    team = _team(trigger="qa", auto_close_unanswered=True)
    req = _request(team)
    old = timezone.now() - timedelta(hours=10)
    Request.objects.filter(pk=req.pk).update(created_at=old, last_activity_at=old)

    auto_close_tick()

    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED

    text = app_logs.text
    assert f"#{req.id}" in text, f"Missing closed request ID {text!r}"
    assert "qa" in text, f"Missing team {text!r}"
    assert "reason=" in text, f"Missing timer name {text!r}"


def test_health_issues_reach_the_log_not_only_slack(app_logs, monkeypatch):
    """Health issues must be logged even when Slack notification cannot run.

    Otherwise an expired token or missing channel also hides the original
    PostgreSQL, Redis, or token-health failure from `kubectl logs`.
    """
    from core.services import ops_notify

    monkeypatch.setattr(ops_notify, "ops_alerts_enabled", lambda: True)
    monkeypatch.setattr(ops_notify, "get_ops_alert_channel_id", lambda: "C_OPS")
    monkeypatch.setattr(
        ops_notify,
        "collect_health_issues",
        lambda: [ops_notify.HealthIssue("db_down", "critical", "PostgreSQL is down.")],
    )
    monkeypatch.setattr(
        ops_notify, "send_ops_slack_message", lambda *a, **kw: False
    )

    ops_notify.run_health_notifications(MagicMock())

    text = app_logs.text
    assert "db_down" in text, f"Missing error details {text!r}"
    assert "critical" in text


def test_roster_status_cache_failure_identifies_operation_without_payload(app_logs, monkeypatch):
    from core.services.duty import sync_status as history
    from core.services.duty.sheet_sync import sync_team_sheet

    team = _team()

    def unavailable(*args, **kwargs):
        raise ConnectionError("private-service-address")

    monkeypatch.setattr(history.cache, "get", unavailable)
    monkeypatch.setattr(history.cache, "set", unavailable)
    assert sync_team_sheet(team, check_only=True).outcome == "not_configured"
    notices = [r.getMessage() for r in app_logs.records if r.name == "support_comms.duty.sync_status"]
    for operation in ("read", "write"):
        assert any(f"operation={operation}" in msg and f"team_id={team.pk}" in msg
                   and "source=sheet" in msg and "check_only=True" in msg
                   and "error=ConnectionError" in msg for msg in notices)
    assert "private-service-address" not in app_logs.text


def test_every_app_logger_lives_under_support_comms():
    """All application loggers must inherit the configured support_comms handler.

    A logger outside that tree, such as `getLogger(__name__)`, silently loses INFO
    records in Celery workers and beat when they run at warning level.
    """
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parent.parent
    pattern = re.compile(r"getLogger\(\s*([^)]*?)\s*\)")
    offenders = []
    for path in [*(root / "core").rglob("*.py"), *(root / "bolt").rglob("*.py")]:
        if "/migrations/" in path.as_posix():
            continue
        for index, line in enumerate(path.read_text(encoding="utf-8").split("\n")):
            match = pattern.search(line)
            if match and not match.group(1).startswith('"support_comms'):
                offenders.append(f"{path.relative_to(root).as_posix()}:{index + 1}")
    assert not offenders, "Loggers outside the support_comms namespace " + ", ".join(offenders)


def test_request_creation_links_thread_to_request_id(app_logs, monkeypatch):
    """Request creation must log the mapping from `thread_ts` to request ID.

    That correlation connects a reported Slack thread to mirror, SLA, and
    automatic-closure records. Exercise the real submission path here.
    """
    from bolt.handlers import create_request
    from core.services.payload import encode_payload
    from core.services.slack_profile import SlackAuthorProfile

    monkeypatch.setattr(
        create_request,
        "fetch_author_profile",
        lambda client, user_id: SlackAuthorProfile(name="Author", department=""),
    )
    team = _team(trigger="qa")
    payload = {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "100.1",
        "invocation_ts": "100.1",
        "author": "U_AUTHOR",
        "tail": "помогите",
    }
    view = {"state": {"values": {}}, "private_metadata": encode_payload(payload)}
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.7"}

    create_request.handle_create_submit(MagicMock(), {}, view, client)

    req = Request.objects.get(source_root_ts="100.1")
    text = app_logs.text
    assert f"request #{req.id} created" in text, f"Missing request creation log {text!r}"
    assert "100.1" in text, f"Missing source thread timestamp {text!r}"
    assert "200.7" in text, f"Missing team card timestamp {text!r}"
    assert "qa" in text
