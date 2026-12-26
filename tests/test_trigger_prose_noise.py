"""Ignore ordinary prose that resembles a command."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from bolt.handlers import trigger_message
from core.models import BotSettings, ProcessedEvent, Team
from core.services.settings_resolver import bump_version as bump_settings

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _tilde_prefix():
    bump_settings()
    bs = BotSettings.load()
    bs.trigger_prefix = "~"
    bs.save()
    bump_settings()


def _team(trigger="helpdesk"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id="C_INT", created_by="t"
    )


def _client():
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "900.5"}
    return client


def _event(text, *, ts="900.1", user="U_PROSE"):
    return {
        "channel": "C_SRC",
        "channel_type": "channel",
        "ts": ts,
        "user": user,
        "text": text,
    }


def test_tilde_number_in_prose_is_not_an_invocation():
    """A sprint total line like "9 tasks, ~47 SP" — the bot replied to this."""
    _team()
    client = _client()

    was_trigger = trigger_message.handle_message(
        _event("В очереди ~47 задач."),
        client,
    )

    assert was_trigger is False, "prose must fall through to the mirror"
    client.chat_postEphemeral.assert_not_called()
    client.chat_postMessage.assert_not_called()


def test_digit_only_trigger_at_message_start_is_not_an_invocation():
    """A report can open with the number too: "~5 tasks this sprint"."""
    _team()
    client = _client()

    was_trigger = trigger_message.handle_message(
        _event("~5 задач в неделю."), client
    )

    assert was_trigger is False
    client.chat_postEphemeral.assert_not_called()
    client.chat_postMessage.assert_not_called()


def test_midtext_unknown_word_is_silent_and_releases_the_claim():
    """A message like "check ~wtf in the log" is prose. Before the fix it consumed the event:
    an ephemeral hint fired AND the message never reached the mirror,
    because handle_message reported it as served."""
    _team()
    client = _client()

    was_trigger = trigger_message.handle_message(
        _event("глянь ~wtf в логе, там что-то странное"), client
    )

    assert was_trigger is False, "must fall through to the mirror"
    client.chat_postEphemeral.assert_not_called()
    assert not ProcessedEvent.objects.exists(), (
        "the idempotency claim must be released so the mirror path owns the event"
    )


def test_known_trigger_midtext_still_prompts():
    _team("helpdesk")
    client = _client()

    was_trigger = trigger_message.handle_message(
        _event("Нужна помощь ~helpdesk\nРассказываю: ..."),
        client,
    )

    assert was_trigger is True
    client.chat_postMessage.assert_called_once()


def test_unknown_trigger_at_message_start_still_hints():
    """A message that BEGINS with the prefix is an unambiguous invocation
    attempt — the typo hint must survive for it."""
    _team("helpdesk")
    client = _client()

    was_trigger = trigger_message.handle_message(
        _event("~helpdes не работает вход", user="U_TYPO"), client
    )

    assert was_trigger is True
    client.chat_postEphemeral.assert_called_once()
    text = client.chat_postEphemeral.call_args.kwargs.get("text") or ""
    assert "helpdes" in text
