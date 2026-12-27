"""Single-channel mode, where source equals internal, and channel-scoped mirror routing."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from bolt.handlers import create_request, mirror
from core.models import Request, RequestStatus, Team
from core.services.slack_profile import SlackAuthorProfile

pytestmark = pytest.mark.django_db


def _team(trigger="qa"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )


def _request(team, **kw):
    defaults = dict(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        author_name="Тест Автор",
        question_text="вопрос",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def _thread_event(*, channel, thread_ts, ts, text="уточнение", user="U_AUTH"):
    return {
        "channel": channel,
        "channel_type": "channel",
        "thread_ts": thread_ts,
        "ts": ts,
        "user": user,
        "text": text,
    }


def test_source_or_internal_q_scopes_internal_thread_by_channel():
    """Match an internal thread timestamp only within the team internal channel."""
    from core.services.thread_routing import thread_match

    team = _team()  # internal_channel_id = "C_INT_qa"
    req = _request(team, internal_thread_ts="200.0")

    # A foreign-channel message happens to share the internal thread timestamp.
    foreign = thread_match("C_OTHER", "200.0")
    assert not Request.objects.filter(foreign).filter(pk=req.pk).exists()

    # The same timestamp correctly matches inside the real team internal channel.
    own = thread_match("C_INT_qa", "200.0")
    assert Request.objects.filter(own).filter(pk=req.pk).exists()


def test_mirror_skipped_in_single_channel_mode():
    """When source and internal are the same channel, keep one thread and skip mirror delivery."""
    team = _team()
    req = _request(
        team,
        single_channel=True,
        source_channel_id="C_INT_qa",  # == internal
        source_root_ts="100.0",
    )
    assert req.single_channel is True

    called: list[int] = []
    orig = mirror.mirror_message_to_internal
    mirror.mirror_message_to_internal = lambda *a, **k: called.append(1)  # type: ignore[assignment]
    try:
        event = _thread_event(channel="C_INT_qa", thread_ts="100.0", ts="100.5")
        mirror.handle_possible_mirror(event, MagicMock())
    finally:
        mirror.mirror_message_to_internal = orig  # type: ignore[assignment]

    assert called == [], "The same thread must never receive its own copies."


def test_mirror_still_runs_for_separate_channels():
    """Separate-channel mode continues to mirror messages normally."""
    team = _team()
    _request(team, single_channel=False)  # C_SRC != C_INT_qa

    called: list[int] = []
    orig = mirror.mirror_message_to_internal
    mirror.mirror_message_to_internal = lambda *a, **k: called.append(1)  # type: ignore[assignment]
    try:
        event = _thread_event(channel="C_SRC", thread_ts="100.0", ts="100.5")
        mirror.handle_possible_mirror(event, MagicMock())
    finally:
        mirror.mirror_message_to_internal = orig  # type: ignore[assignment]

    assert called == [1], "Different channels need a delivery path."


def _create_payload(team, *, channel, thread_ts="100.0"):
    return {
        "team_id": team.id,
        "channel": channel,
        "thread_ts": thread_ts,
        "invocation_ts": thread_ts,
        "author": "U_AUTH",
        "tail": "тест",
        "prompt_ts": "100.5",
    }


def _assert_status_replaced_the_prompt(client):
    """One call — one message: the request status lands on the create-prompt
    message itself, and no separate acknowledgement is posted next to it."""
    client.chat_update.assert_called_once()
    assert client.chat_update.call_args.kwargs["ts"] == "100.5"
    ack_calls = [
        c
        for c in client.chat_postMessage.call_args_list
        if "Запрос #" in (c.kwargs.get("text") or "")
        and not c.kwargs.get("blocks")
    ]
    assert not ack_calls, "Update the invitation with the status without sending another acknowledgement."


@patch("bolt.handlers.create_request.fetch_author_profile")
def test_single_channel_detected_and_card_in_source_thread(mock_profile):
    """Detect single-channel mode and post the card as a source-thread reply."""
    mock_profile.return_value = SlackAuthorProfile(name="", department="")
    team = Team.objects.create(
        trigger="helpdesk", internal_channel_id="C_SAME", created_by="t"
    )
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "300.0", "ok": True}

    create_request._process_create(
        client, team, _create_payload(team, channel="C_SAME"), None, "normal", "вопрос"
    )

    req = Request.objects.get(team=team)
    assert req.single_channel is True

    card_calls = [
        c for c in client.chat_postMessage.call_args_list if c.kwargs.get("blocks")
    ]
    assert card_calls, "Expected a request card."
    assert all(c.kwargs.get("thread_ts") == "100.0" for c in card_calls), (
        "Post the card as a reply in the shared thread."
    )

    _assert_status_replaced_the_prompt(client)


@patch("bolt.handlers.create_request.fetch_author_profile")
def test_separate_channels_keep_card_and_ack(mock_profile):
    """Separate-channel mode posts a root card internally; the acknowledgement
    is the create-prompt message edited in place, not a second post."""
    mock_profile.return_value = SlackAuthorProfile(name="", department="")
    team = Team.objects.create(
        trigger="helpdesk", internal_channel_id="C_INT", created_by="t"
    )
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "300.0", "ok": True}

    create_request._process_create(
        client, team, _create_payload(team, channel="C_SRC"), None, "normal", "вопрос"
    )

    req = Request.objects.get(team=team)
    assert req.single_channel is False

    card_calls = [
        c for c in client.chat_postMessage.call_args_list if c.kwargs.get("blocks")
    ]
    assert card_calls
    assert all(c.kwargs.get("channel") == "C_INT" for c in card_calls)
    # The card is an internal root, not a reply in the source thread.
    assert all(c.kwargs.get("thread_ts") is None for c in card_calls)

    _assert_status_replaced_the_prompt(client)


def test_single_channel_reply_touches_activity():
    """A reply in the shared thread must refresh last_activity_at.

    Mirror delivery is skipped in single-channel mode, so activity tracking cannot depend on successful mirroring."""
    from datetime import timedelta

    team = _team()
    stale = timezone.now() - timedelta(hours=5)
    req = _request(
        team,
        single_channel=True,
        source_channel_id="C_INT_qa",
        source_root_ts="100.0",
        last_activity_at=stale,
    )

    event = _thread_event(channel="C_INT_qa", thread_ts="100.0", ts="100.5")
    mirror.handle_possible_mirror(event, MagicMock())

    req.refresh_from_db()
    assert req.last_activity_at > stale, (
        "An ordinary reply must advance last_activity_at in a shared thread."
    )


def _action_ids(blocks: list) -> list[str]:
    ids: list[str] = []
    for b in blocks:
        for el in b.get("elements", []):
            if el.get("action_id"):
                ids.append(el["action_id"])
    return ids


def _button_by_action(blocks: list, action_id: str) -> dict | None:
    for b in blocks:
        for el in b.get("elements", []):
            if el.get("action_id") == action_id:
                return el
    return None


def test_single_channel_card_shows_mark_answered_button():
    """A single-channel card offers status-only Mark answered instead of an answer modal."""
    from bolt.blocks import internal_post
    from bolt.constants import ANSWER_REQUEST_BUTTON, MARK_ANSWERED_BUTTON

    team = _team()
    req = _request(team, single_channel=True, source_channel_id="C_INT_qa")
    blocks = internal_post.build(req)
    ids = _action_ids(blocks)

    assert MARK_ANSWERED_BUTTON in ids
    assert ANSWER_REQUEST_BUTTON not in ids
    btn = _button_by_action(blocks, MARK_ANSWERED_BUTTON)
    assert btn["text"]["text"] == "Отвечено"
    assert btn["value"] == str(req.id)


def test_separate_channels_card_keeps_answer_button():
    """A separate-channel card keeps the answer action that delivers into the source thread."""
    from bolt.blocks import internal_post
    from bolt.constants import ANSWER_REQUEST_BUTTON, MARK_ANSWERED_BUTTON

    team = _team()
    req = _request(team, single_channel=False)
    ids = _action_ids(internal_post.build(req))

    assert ANSWER_REQUEST_BUTTON in ids
    assert MARK_ANSWERED_BUTTON not in ids


def test_mark_answered_sets_status_without_posting(monkeypatch):
    """Mark answered transitions OPEN to ANSWERED and updates the card without posting or opening a modal."""
    from bolt.handlers import answer

    team = _team()
    req = _request(team, single_channel=True, source_channel_id="C_INT_qa")
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)

    answer.handle_mark_answered_button(
        MagicMock(),
        {"user": {"id": "U_RESP"}, "actions": [{"value": str(req.id)}]},
        client,
    )

    req.refresh_from_db()
    assert req.status == RequestStatus.ANSWERED
    assert req.answered_at is not None
    assert req.answered_by_user_id == "U_RESP"
    client.chat_update.assert_called_once()  # The card is updated.
    client.chat_postMessage.assert_not_called()  # Do not post a separate answer.
    client.views_open.assert_not_called()  # Do not open a modal.


def test_mark_answered_idempotent_on_reclick(monkeypatch):
    """Clicking Mark answered again preserves both status and the original answered_at."""
    from bolt.handlers import answer

    team = _team()
    req = _request(team, single_channel=True, source_channel_id="C_INT_qa")
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)
    body = {"user": {"id": "U_RESP"}, "actions": [{"value": str(req.id)}]}

    answer.handle_mark_answered_button(MagicMock(), body, client)
    req.refresh_from_db()
    first_answered = req.answered_at

    answer.handle_mark_answered_button(MagicMock(), body, client)
    req.refresh_from_db()
    assert req.status == RequestStatus.ANSWERED
    assert req.answered_at == first_answered, "A repeated click must preserve answered_at."


def test_sla_breach_posts_once_in_single_channel(monkeypatch):
    """In one shared thread, post only the internal SLA notice to avoid duplicate consecutive alerts."""
    from datetime import timedelta

    from freezegun import freeze_time

    from core.models import RequestUrgency
    from core.tasks import sla_tick

    mock_slack = MagicMock()
    mock_slack.chat_postMessage.return_value = {"ok": True, "ts": "400.1"}
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team = _team()  # internal_channel_id = C_INT_qa
    with freeze_time("2026-04-20 12:00:00", tz_offset=0):  # A working hour.
        past = timezone.now() - timedelta(hours=1)
        req = _request(
            team,
            single_channel=True,
            source_channel_id="C_INT_qa",  # == internal
            source_root_ts="200.2",
            internal_thread_ts="300.3",
            internal_channel_id=team.internal_channel_id,
            urgency=RequestUrgency.NORMAL,
            sla_deadline=past,
            sla_breach_notified_at=None,
        )
        sla_tick()

    req.refresh_from_db()
    assert req.sla_breach_notified_at is not None
    posts = mock_slack.chat_postMessage.call_args_list
    assert len(posts) == 1, f"Expected one shared-thread reminder, got {len(posts)}"


def test_sla_breach_posts_twice_in_separate_channels(monkeypatch):
    """With separate channels, send SLA notices to both internal responders and the source requester."""
    from datetime import timedelta

    from freezegun import freeze_time

    from core.models import RequestUrgency
    from core.tasks import sla_tick

    mock_slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team = _team()
    with freeze_time("2026-04-20 12:00:00", tz_offset=0):
        past = timezone.now() - timedelta(hours=1)
        _request(
            team,
            single_channel=False,
            source_channel_id="C_SRC",
            source_root_ts="200.2",
            internal_thread_ts="300.3",
            internal_channel_id=team.internal_channel_id,
            urgency=RequestUrgency.NORMAL,
            sla_deadline=past,
            sla_breach_notified_at=None,
        )
        sla_tick()

    posts = mock_slack.chat_postMessage.call_args_list
    assert len(posts) == 2, "Both separate channels must receive the reminder."


def test_single_channel_card_does_not_requote_the_author():
    """In single-channel mode the card is posted into the author's own thread,
    right under their message. Quoting that message back reprints on screen
    what the reader has just read two lines above."""
    from bolt.blocks import internal_post

    team = _team("solo")
    req = _request(team, single_channel=True, question_text="починити почту")

    texts = [
        b.get("text", {}).get("text", "")
        for b in internal_post.build(req)
        if b.get("type") == "section"
    ]
    assert not any(t.startswith("> ") for t in texts), (
        f"single-channel card must not quote the request body: {texts!r}"
    )


def test_two_channel_card_still_quotes_the_author():
    """With separate channels the requester's thread is invisible to the team,
    so the quote is the only place the question is readable."""
    from bolt.blocks import internal_post

    team = _team("duo")
    req = _request(team, single_channel=False, question_text="починити почту")

    texts = [
        b.get("text", {}).get("text", "")
        for b in internal_post.build(req)
        if b.get("type") == "section"
    ]
    assert any(t.startswith("> починити почту") for t in texts), texts
