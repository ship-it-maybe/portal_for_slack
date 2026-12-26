"""Trigger message isn't mirrored; hint posted on a bare @mention."""

from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from bolt.handlers import trigger_message
from core.models import Request, RequestStatus, Team
from core.services.settings_resolver import bump_version as bump_settings

pytestmark = pytest.mark.django_db


def _team(trigger="qa"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )


def _request(team):
    return Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        question_text="вопрос",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )


def _thread_event(text="уточнение", *, ts="100.1"):
    return {
        "channel": "C_SRC",
        "channel_type": "channel",
        "thread_ts": "100.0",
        "ts": ts,
        "user": "U_AUTH",
        "text": text,
    }


def test_trigger_message_returns_true_for_parsed_trigger():
    bump_settings()
    team = _team("helpdesk")
    _request(team)
    client = MagicMock()

    was_trigger = trigger_message.handle_message(
        _thread_event("!helpdesk ещё раз", ts="100.2"),
        client,
    )

    assert was_trigger is True


def test_mirror_guard_skips_when_trigger_detected(monkeypatch):
    """Same logic as listeners._on_message: trigger → no mirror."""
    from bolt.handlers import mirror, trigger_message

    bump_settings()
    team = _team("helpdesk")
    _request(team)
    event = _thread_event("!helpdesk снова", ts="100.3")
    client = MagicMock()
    mirror_calls = []
    monkeypatch.setattr(
        mirror, "handle_possible_mirror", lambda e, c: mirror_calls.append(1)
    )

    was_trigger = trigger_message.handle_message(event, client)
    if not was_trigger:
        mirror.handle_possible_mirror(event, client)

    assert was_trigger is True
    assert mirror_calls == []


def test_bare_mention_posts_hint():
    bump_settings()
    client = MagicMock()
    event = {
        "channel": "C1",
        "channel_type": "channel",
        "ts": "1.0",
        "user": "U1",
        "text": "<@UBOT>",
    }

    trigger_message.handle_mention(event, client)

    client.chat_postEphemeral.assert_called_once()
    hint = client.chat_postEphemeral.call_args.kwargs.get("text", "")
    assert "триггер" in hint.lower()
    assert "thread_ts" not in client.chat_postEphemeral.call_args.kwargs


def test_top_level_trigger_prompt_opens_the_invocation_thread():
    """Since the prompt became a real message (PR 41), a top-level invocation
    gets it as the first reply in its own thread — thread_ts is the
    invocation's ts.

    The two tests this replaces still asserted the pre-41 ephemeral and
    stayed green in full runs by accident: earlier tests in this file drain
    the in-process rate limiter for the shared user, so the flow ended in
    the rate-limit ephemeral instead of the prompt. Standalone they failed.
    Distinct user ids below keep the rate limiter out of the picture.
    """
    bump_settings()
    _team("helpdesk")
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "100.9"}
    event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "ts": "100.0",
        "user": "U_TOP_LEVEL",
        "text": "!helpdesk вопрос",
    }

    assert trigger_message.handle_message(event, client) is True

    client.chat_postEphemeral.assert_not_called()
    client.chat_postMessage.assert_called_once()
    assert client.chat_postMessage.call_args.kwargs.get("thread_ts") == "100.0"


def test_thread_reply_trigger_prompt_lands_in_the_same_thread():
    bump_settings()
    _team("helpdesk")
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "100.9"}
    event = {
        "channel": "C_SRC",
        "channel_type": "channel",
        "thread_ts": "100.0",
        "ts": "100.2",
        "user": "U_THREAD_REPLY",
        "text": "!helpdesk уточнение",
    }

    assert trigger_message.handle_message(event, client) is True

    client.chat_postEphemeral.assert_not_called()
    client.chat_postMessage.assert_called_once()
    assert client.chat_postMessage.call_args.kwargs.get("thread_ts") == "100.0"


def _root_event(text, *, ts="900.1", user="U_AUTH"):
    return {
        "channel": "C_SRC",
        "channel_type": "channel",
        "ts": ts,
        "user": user,
        "text": text,
    }


def test_failed_trigger_releases_the_idempotency_claim(monkeypatch):
    """The claim is taken before any work, so a crash mid-flow leaves it held
    forever: the user got no prompt, and every Slack redelivery of the same
    event is then discarded as a duplicate. The request becomes impossible to
    raise until the message is retyped, with nothing to show for it."""
    from core.models import ProcessedEvent
    from core.services.idempotency import make_event_key

    bump_settings()
    _team("boom")

    def _explode(*a, **k):
        raise RuntimeError("Slack block builder is unhappy")

    monkeypatch.setattr(trigger_message.ephemeral, "build_create_prompt", _explode)

    with pytest.raises(RuntimeError):
        trigger_message.handle_message(_root_event("!boom не открылось"), MagicMock())

    key = make_event_key("C_SRC", "900.1", kind="trigger")
    assert not ProcessedEvent.objects.filter(event_key=key).exists(), (
        "a failed attempt must not keep the event claimed — Slack's retry is "
        "the only remaining chance to serve the user"
    )


def test_duplicate_trigger_event_is_logged_at_info(caplog):
    """Every other terminal reason reports itself at INFO. The duplicate skip
    stayed at DEBUG, which the deployed default log level drops — so the one
    branch that shows the user nothing at all also left no trace."""
    import logging

    from core.services.idempotency import make_event_key, mark_processed

    bump_settings()
    _team("dup")
    mark_processed(make_event_key("C_SRC", "901.1", kind="trigger"))

    # The project logger sets propagate=False, so caplog's root handler never
    # sees these records — attach it to the logger under test directly.
    trigger_logger = logging.getLogger("support_comms.trigger")
    trigger_logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.INFO, logger="support_comms.trigger"):
            trigger_message.handle_message(
                _root_event("!dup повтор", ts="901.1"), MagicMock()
            )
    finally:
        trigger_logger.removeHandler(caplog.handler)

    assert any("duplicate" in r.getMessage() for r in caplog.records), caplog.text
