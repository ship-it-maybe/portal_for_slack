"""Closed thread: don't spam it, and let the request be reopened.

After a request is closed, participants keep discussing the topic in the
same thread, and that used to break. The "Request closed, create a new one"
ephemeral was sent on EVERY message in the closed thread, and there was no
reopen mechanism at all — the only way out was to file a new request and
lose the discussion context.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from bolt.handlers import mirror
from core.models import Request, RequestStatus, Team

pytestmark = pytest.mark.django_db


def _team():
    return Team.objects.create(
        trigger="qa", internal_channel_id="C_INT", created_by="t"
    )


def _closed_request(team, **kw):
    defaults = dict(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        author_name="Автор",
        question_text="вопрос",
        status=RequestStatus.CLOSED,
        last_activity_at=timezone.now(),
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def _event(ts):
    return {
        "channel": "C_SRC",
        "channel_type": "channel",
        "thread_ts": "100.0",
        "ts": ts,
        "user": "U_AUTH",
        "text": "продолжаем разгонять",
    }


def test_closed_notice_sent_once_per_thread():
    team = _team()
    _closed_request(team)
    client = MagicMock()

    mirror.handle_possible_mirror(_event("100.1"), client)
    mirror.handle_possible_mirror(_event("100.2"), client)
    mirror.handle_possible_mirror(_event("100.3"), client)

    assert client.chat_postMessage.call_count == 1, (
        "Show one notice per closed thread."
    )


def test_closed_notice_is_a_real_thread_message_not_an_ephemeral():
    """The notice carries an ACTION — the "Reopen" button. An ephemeral is the
    wrong carrier for that: Slack does not guarantee its delivery, and if it
    never arrives there is nothing left to reopen with. The dedup on
    `closed_notice_sent_at` (the test above) already keeps an ordinary message
    from turning into spam."""
    team = _team()
    _closed_request(team)
    client = MagicMock()

    mirror.handle_possible_mirror(_event("100.1"), client)

    client.chat_postEphemeral.assert_not_called()
    kwargs = client.chat_postMessage.call_args.kwargs
    assert kwargs["channel"] == "C_SRC"
    assert kwargs["thread_ts"] == "100.0"


def test_closed_notice_offers_reopen_button():
    """Instead of "create a new one", let the current request be reopened."""
    from bolt.constants import REOPEN_REQUEST_BUTTON

    team = _team()
    req = _closed_request(team)
    client = MagicMock()

    mirror.handle_possible_mirror(_event("100.1"), client)

    kwargs = client.chat_postMessage.call_args.kwargs
    blocks = kwargs.get("blocks") or []
    ids = [
        el.get("action_id")
        for b in blocks
        for el in b.get("elements", [])
    ]
    assert REOPEN_REQUEST_BUTTON in ids
    values = [
        el.get("value")
        for b in blocks
        for el in b.get("elements", [])
        if el.get("action_id") == REOPEN_REQUEST_BUTTON
    ]
    assert values == [str(req.id)]


def test_reopen_returns_request_to_work(monkeypatch):
    """The button returns the request to work: CLOSED → OPEN, thread live again."""
    from bolt.handlers import answer

    team = _team()
    req = _closed_request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)

    answer.handle_reopen_button(
        MagicMock(),
        {"user": {"id": "U_AUTH"}, "actions": [{"value": str(req.id)}]},
        client,
    )

    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN
    assert req.closed_at is None


def test_reopen_denied_for_user_outside_internal_channel(monkeypatch):
    """Blocker: `handle_reopen_button` didn't check internal-channel
    membership — an outsider who wrote in the thread of a closed public
    request could click "Return to work" and re-trigger mirroring of the
    thread into the team's private channel. Same guard as the neighboring
    buttons (Answer/Clarify/Close): on rejection — an ephemeral, the request
    stays CLOSED, the card/thread are untouched."""
    from bolt.handlers import answer

    team = _team()
    req = _closed_request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: False)

    answer.handle_reopen_button(
        MagicMock(),
        {"user": {"id": "U_OUTSIDER"}, "actions": [{"value": str(req.id)}]},
        client,
    )

    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED
    assert client.chat_update.call_count == 0
    assert client.chat_postMessage.call_count == 0
    assert client.chat_postEphemeral.call_count == 1
    ephemeral_kwargs = client.chat_postEphemeral.call_args.kwargs
    assert ephemeral_kwargs.get("user") == "U_OUTSIDER"
    assert ephemeral_kwargs.get("channel") == team.internal_channel_id


def test_reopen_denial_reaches_the_channel_where_the_button_was_pressed(monkeypatch):
    """The denial used to go as an ephemeral into the INTERNAL channel — to a
    person who by definition is not in it, otherwise there would be no denial.
    Slack answers `user_not_in_channel`, so nothing was seen at all and the
    button in the source thread simply looked broken. Address it to the
    channel where the button was actually pressed."""
    from bolt.handlers import answer

    team = _team()
    req = _closed_request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: False)

    answer.handle_reopen_button(
        MagicMock(),
        {
            "user": {"id": "U_OUTSIDER"},
            "actions": [{"value": str(req.id)}],
            "container": {
                "type": "message",
                "channel_id": "C_SRC",
                "message_ts": "100.9",
                "thread_ts": "100.0",
            },
        },
        client,
    )

    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED
    kwargs = client.chat_postEphemeral.call_args.kwargs
    assert kwargs.get("channel") == "C_SRC"
    assert kwargs.get("thread_ts") == "100.0"
    assert kwargs.get("user") == "U_OUTSIDER"


def test_close_notice_does_not_unfurl_the_thread_link(monkeypatch):
    """The close notice carries a permalink to the very thread it is posted in.
    Without unfurl suppression Slack expands that link into a half-screen
    preview card, so closing a request buries the thread under a banner."""
    from bolt.handlers import answer

    team = _team()
    req = _closed_request(team, status=RequestStatus.ANSWERED)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)

    answer.handle_close_button(
        MagicMock(),
        {"user": {"id": "U_TEAM"}, "actions": [{"value": str(req.id)}]},
        client,
    )

    kwargs = client.chat_postMessage.call_args.kwargs
    assert kwargs.get("unfurl_links") is False
    assert kwargs.get("unfurl_media") is False


def test_close_notice_has_no_self_referential_link(monkeypatch):
    """The notice is posted into the source thread and used to link back to
    that same thread. A reader is already there, so the link buys nothing and
    costs a preview card. Say «this thread», don't link it."""
    from bolt.handlers import answer

    team = _team()
    req = _closed_request(team, status=RequestStatus.ANSWERED)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)

    answer.handle_close_button(
        MagicMock(),
        {"user": {"id": "U_TEAM"}, "actions": [{"value": str(req.id)}]},
        client,
    )

    # The author profile link stays — that is the project convention instead
    # of an @mention. What must go is the archive link to the thread itself.
    text = client.chat_postMessage.call_args.kwargs["text"]
    assert "/archives/" not in text, f"close notice must not link its own thread: {text!r}"


def test_reopen_notice_does_not_unfurl(monkeypatch):
    """Same contract on the reopen path: one event — one quiet line."""
    from bolt.handlers import answer

    team = _team()
    req = _closed_request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)

    answer.handle_reopen_button(
        MagicMock(),
        {"user": {"id": "U_AUTH"}, "actions": [{"value": str(req.id)}]},
        client,
    )

    kwargs = client.chat_postMessage.call_args.kwargs
    assert kwargs.get("unfurl_links") is False
    assert kwargs.get("unfurl_media") is False


def test_reopen_allows_notice_again_after_next_close():
    """Dedup must not "stick": after reopening and closing again, the notice
    is due again."""
    team = _team()
    req = _closed_request(team)
    client = MagicMock()

    mirror.handle_possible_mirror(_event("100.1"), client)
    assert client.chat_postMessage.call_count == 1

    Request.objects.filter(pk=req.pk).update(
        status=RequestStatus.OPEN, closed_notice_sent_at=None
    )
    Request.objects.filter(pk=req.pk).update(status=RequestStatus.CLOSED)

    mirror.handle_possible_mirror(_event("100.4"), client)
    assert client.chat_postMessage.call_count == 2
