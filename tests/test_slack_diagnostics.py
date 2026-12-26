"""Incident breadcrumbs must survive INFO without exposing Slack payloads."""

import io
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def records():
    from core.settings.logging import JsonFormatter

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("support_comms")
    level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    logger.removeHandler(handler)
    logger.setLevel(level)


def body(ts="100.1"):
    return {"event_id": "EvTEST123", "type": "event_callback", "token": "PRIVATE_TOKEN",
            "event": {"type": "message", "channel": "C_TEST", "ts": ts,
                      "user": "U_PRIVATE", "text": "PRIVATE_MESSAGE", "blocks": ["PRIVATE_BLOCK"]}}


def test_socket_receipt_and_control_messages_do_not_log_payload(records):
    from core.slack_diagnostics import observe_socket

    client = SimpleNamespace(on_message_listeners=[], session_id=lambda: "session-test")
    observe_socket(client)
    receive, = client.on_message_listeners
    receive(json.dumps({"type": "events_api", "envelope_id": "envelope-test", "payload": body(),
                        "retry_attempt": 1, "retry_reason": "timeout"}))
    receive(json.dumps({"type": "hello", "num_connections": 2}))
    receive(json.dumps({"type": "disconnect", "reason": "refresh_requested"}))
    logs = records()
    assert logs[0]["slack"]["event_id"] == "EvTEST123"
    assert logs[0]["slack"]["event_ts"] == "100.1"
    assert logs[0]["slack"]["envelope_id"] == "envelope-test"
    assert "retry_attempt=1" in logs[0]["message"]
    assert "connections=2" in logs[1]["message"]
    assert "refresh_requested" in logs[2]["message"]
    assert "PRIVATE" not in json.dumps(logs)


def test_handler_context_is_thread_local_and_cleared_after_failure(records):
    from core.slack_diagnostics import diagnosed

    barrier = Barrier(2)

    @diagnosed
    def handle(body):
        barrier.wait(timeout=3)
        logging.getLogger("support_comms.probe").info("business decision")
        if body["event"]["ts"] == "100.1":
            raise ValueError("PRIVATE_EXCEPTION_PAYLOAD")
        return "result"

    with ThreadPoolExecutor(max_workers=2) as pool:
        failed = pool.submit(handle, body("100.1"))
        success = pool.submit(handle, body("100.2"))
        with pytest.raises(ValueError):
            failed.result()
        assert success.result() == "result"
        pool.submit(logging.getLogger("support_comms.probe").info, "outside handler").result()
    logs = records()
    decisions = [r for r in logs if r["message"] == "business decision"]
    assert {r["slack"]["event_ts"] for r in decisions} == {"100.1", "100.2"}
    assert any("failed" in r["message"] and "ValueError" in r["message"] for r in logs)
    assert "slack" not in logs[-1]
    assert "PRIVATE" not in json.dumps(logs)


def test_unexpected_metadata_does_not_prevent_handler_or_error_reporting(records):
    """Diagnostics must not break dispatch when optional Slack fields aren't objects."""
    from core.slack_diagnostics import diagnosed, log_dispatch_error

    payload = {"type": "block_actions", "channel": "C_TEST", "event": [], "view": "PRIVATE"}

    @diagnosed
    def handle(body):
        return "handled"

    assert handle(payload) == "handled"
    log_dispatch_error(ValueError("PRIVATE"), payload)
    assert "PRIVATE" not in json.dumps(records())


@pytest.mark.django_db
@pytest.mark.parametrize("event_type", ["message", "app_mention"])
def test_registered_listener_traces_real_trigger_and_slack_failure(event_type, records):
    from bolt.listeners import register
    from core.models import Team
    from slack_sdk.errors import SlackApiError

    Team.objects.create(trigger="qa", internal_channel_id="C_INTERNAL", created_by="test")
    registered = {}
    app = Mock()
    app.event.side_effect = lambda name: lambda fn: registered.setdefault(name, fn)
    register(app)
    payload = body()
    payload["event"]["type"] = event_type
    payload["event"]["text"] = "!qa PRIVATE_MESSAGE" if event_type == "message" else "<@UBOT> qa PRIVATE_MESSAGE"
    client = Mock()
    client.chat_postMessage.side_effect = SlackApiError("PRIVATE_ERROR", {"error": "not_in_channel"})
    ack = Mock()
    registered[event_type](event=payload["event"], body=payload, client=client, ack=ack)
    ack.assert_called_once()
    client.chat_postMessage.assert_called_once()
    logs = records()
    failure = next(r for r in logs if "create-prompt post failed" in r["message"])
    assert failure["slack"]["event_id"] == "EvTEST123"
    assert failure["slack"]["event_ts"] == "100.1"
    assert "not_in_channel" in failure["message"]
    assert any("handler finished" in r["message"] for r in logs)
    assert "PRIVATE" not in json.dumps(logs)


@pytest.mark.django_db
def test_unmatched_message_has_an_explicit_reason(records):
    from bolt.handlers.trigger_message import handle_message

    assert handle_message(body()["event"], Mock()) is False
    assert any("no_matching_trigger" in r["message"] for r in records())


def test_run_wires_socket_diagnostics_before_start(monkeypatch, records):
    import django
    import runpy
    import slack_bolt.adapter.socket_mode
    import core.health
    import core.slack_client

    client = SimpleNamespace(on_message_listeners=[], is_connected=lambda: True, session_id=lambda: "test")
    handler = Mock(client=client)
    handler.start.side_effect = lambda: client.on_message_listeners[0](json.dumps({"type": "hello"}))
    monkeypatch.setattr(slack_bolt.adapter.socket_mode, "SocketModeHandler", Mock(return_value=handler))
    monkeypatch.setattr(core.health, "run_health_server", Mock())
    monkeypatch.setattr(django, "setup", Mock())  # pytest has already configured Django/log capture
    monkeypatch.setattr(core.slack_client.slack_client, "auth_test", Mock(return_value={"team": "TEST"}))
    runpy.run_module("run", run_name="__main__")
    handler.start.assert_called_once()
    assert any("hello" in r["message"] for r in records())
    assert any("runtime started" in r["message"] for r in records())


def test_formatter_correlates_both_log_formats_with_runtime_and_event(records):
    from core.settings.logging import JsonFormatter, TextFormatter
    from core.slack_diagnostics import diagnosed

    @diagnosed
    def handle(body):
        record = logging.LogRecord("support_comms.probe", logging.INFO, __file__, 1, "decision", (), None)
        structured = json.loads(JsonFormatter().format(record))
        assert structured["runtime_id"]
        assert structured["slack"]["channel"] == "C_TEST"
        text = TextFormatter().format(record)
        assert "100.1" in text and structured["runtime_id"] in text

    handle(body())


@pytest.mark.django_db
def test_sdk_dispatch_keeps_ack_and_listener_argument_injection(monkeypatch, records):
    from bolt import listeners
    from core.slack_diagnostics import observe_socket
    from slack_bolt import App
    from slack_bolt.adapter.socket_mode import SocketModeHandler
    from slack_bolt.authorization import AuthorizeResult

    # Real adapter, Bolt middleware, listener executor and registration. All
    # network operations are replaced; no Slack credentials or socket needed.
    with ThreadPoolExecutor(max_workers=2) as executor:
        app = App(
            authorize=lambda enterprise_id, team_id: AuthorizeResult(
                enterprise_id=enterprise_id, team_id=team_id, bot_token="xoxb-test", bot_user_id="U_BOT"
            ),
            token_verification_enabled=False, listener_executor=executor,
        )
        trigger = Mock(return_value=False)
        mirror = Mock()
        monkeypatch.setattr(listeners.trigger_message, "handle_message", trigger)
        monkeypatch.setattr(listeners.mirror, "handle_possible_mirror", mirror)
        listeners.register(app)
        adapter = SocketModeHandler(app, "xapp-test")
        adapter.client.close()  # Stop background queue runners before deterministic dispatch.
        sent = []
        monkeypatch.setattr(adapter.client, "send_message", sent.append)
        monkeypatch.setattr(
            adapter.client, "enqueue_message",
            lambda raw: adapter.client.run_message_listeners(json.loads(raw), raw),
        )
        observe_socket(adapter.client)
        payload = body()
        payload["team_id"] = "T_TEST"
        adapter.client._on_message(json.dumps({
            "type": "events_api", "envelope_id": "envelope-test", "payload": payload,
        }))
    trigger.assert_called_once()
    mirror.assert_called_once()
    assert json.loads(sent[0])["envelope_id"] == "envelope-test"
    logs = records()
    assert any("handler finished" in r["message"] and r["slack"]["event_id"] == "EvTEST123" for r in logs)
    assert "PRIVATE" not in json.dumps(logs)


def test_dispatch_failure_keeps_frames_without_exception_payload(records):
    from core.slack_diagnostics import log_dispatch_error

    try:
        raise ValueError("PRIVATE_EXCEPTION")
    except ValueError as exc:
        log_dispatch_error(exc, body())
    log, = records()
    assert "ValueError" in log["message"]
    assert "test_slack_diagnostics.py" in log["message"]
    assert log["slack"]["event_id"] == "EvTEST123"
    assert "PRIVATE" not in json.dumps(log)
