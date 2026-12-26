"""Only a member of the team's internal channel may answer or close requests."""

import logging
from unittest.mock import MagicMock

import pytest
from django.utils import timezone
from slack_sdk.errors import SlackApiError

from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK
from bolt.handlers import answer
from core.models import Request, RequestStatus, Team
from core.services.payload import encode_payload

pytestmark = pytest.mark.django_db


def _team():
    return Team.objects.create(
        trigger="own", internal_channel_id="C_OWN", created_by="t"
    )


def _request(team, status=RequestStatus.OPEN):
    return Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="1.1",
        source_invocation_ts="1.1",
        internal_thread_ts="2.2",
        author_user_id="U_AUTH",
        question_text="q",
        status=status,
        last_activity_at=timezone.now(),
    )


def test_answer_button_rejects_non_member():
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_OTHER"]}
    ack = MagicMock()
    body = {
        "trigger_id": "T1",
        "user": {"id": "U_STRANGER"},
        "actions": [{"value": str(req.id)}],
    }

    answer.handle_answer_button(ack, body, client)

    client.views_open.assert_not_called()
    client.chat_postEphemeral.assert_called_once()


def test_close_button_rejects_non_member():
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_OTHER"]}
    ack = MagicMock()
    body = {"user": {"id": "U_STRANGER"}, "actions": [{"value": str(req.id)}]}

    answer.handle_close_button(ack, body, client)

    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN  # A non-member cannot close it.


def test_answer_submit_rejects_non_member():
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_OTHER"]}
    ack = MagicMock()
    body = {"user": {"id": "U_STRANGER"}}
    view = {
        "id": "V1",
        "state": {"values": {ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "ответ"}}}},
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }

    answer.handle_answer_submit(ack, body, view, client)

    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN  # No answer was posted.
    client.chat_postEphemeral.assert_called_once()


def test_member_can_act():
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_MEMBER"]}
    ack = MagicMock()
    body = {
        "trigger_id": "T1",
        "user": {"id": "U_MEMBER"},
        "actions": [{"value": str(req.id)}],
    }

    answer.handle_answer_button(ack, body, client)

    client.views_open.assert_called_once()


def test_member_cache_hit_skips_second_slack_call():
    """A second call within the TTL does not hit Slack again."""
    team = _team()
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_MEMBER"]}

    assert answer._user_in_internal_channel(client, team, "U_MEMBER") is True
    assert answer._user_in_internal_channel(client, team, "U_MEMBER") is True

    client.conversations_members.assert_called_once()


def test_cache_get_failure_falls_back_to_slack_and_does_not_crash(monkeypatch):
    """A `cache.get` failure used to escape the handler because the call was
    outside the guarded block. Treat a cache outage as a miss and continue
    with a live membership check instead of crashing the action handler."""
    team = _team()
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_MEMBER"]}

    def _boom(*a, **k):
        raise ConnectionError("redis unavailable")

    monkeypatch.setattr(answer.cache, "get", _boom)

    assert answer._user_in_internal_channel(client, team, "U_MEMBER") is True
    client.conversations_members.assert_called_once()


def test_cache_set_failure_does_not_grant_access_to_non_member(monkeypatch):
    """A `cache.set` failure used to reach a broad authorization fallback and
    grant access to any user, including non-members. A cache write failure is
    unrelated to the authorization result and must not change the decision
    calculated from the live membership list."""
    team = _team()
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_MEMBER"]}

    def _boom(*a, **k):
        raise ConnectionError("redis unavailable")

    monkeypatch.setattr(answer.cache, "set", _boom)

    assert answer._user_in_internal_channel(client, team, "U_STRANGER") is False


def test_degraded_allow_ttl_is_15_minutes_not_24_hours():
    """The degraded-allow "last known good" snapshot window is
    15 minutes, not the previous 24h — a stale snapshot used to ALLOW is a
    real exposure window (a member removed mid-outage stays trusted for as
    long as the window), so it's kept just long enough to survive a typical
    transient Slack API blip."""
    assert answer._OWNERSHIP_DEGRADED_ALLOW_TTL_SEC == 15 * 60


def test_full_read_caches_degraded_allow_snapshot_with_15min_ttl(monkeypatch):
    """A successful full read writes the durable degraded-allow snapshot with
    exactly `_OWNERSHIP_DEGRADED_ALLOW_TTL_SEC`, not some other value."""
    team = _team()
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_MEMBER"]}

    captured_ttls: list[int] = []
    original_set = answer.cache.set

    def _spy_set(key, value, ttl=None, *a, **k):
        if isinstance(key, str) and "fallback" in key:
            captured_ttls.append(ttl)
        return original_set(key, value, ttl, *a, **k)

    monkeypatch.setattr(answer.cache, "set", _spy_set)

    answer._user_in_internal_channel(client, team, "U_MEMBER")

    assert captured_ttls == [answer._OWNERSHIP_DEGRADED_ALLOW_TTL_SEC]


def test_degraded_allow_snapshot_older_than_window_does_not_grant_access(caplog):
    """A degraded-allow snapshot older than the window is gone (evicted by its
    own TTL) by the time a live read fails — the fallback lookup is then a
    miss, so we fail closed with a retryable error instead of trusting stale
    membership data past its window."""
    team = _team()
    req = _request(team)
    fallback_key = f"ownercheck:members:fallback:{team.internal_channel_id}"

    # Simulate a snapshot that has aged out of its window: `timeout=0` makes
    # Django's cache API expire the entry immediately (per-backend contract —
    # "a timeout of 0 won't cache the value at all"), which is behaviorally
    # identical to a real snapshot that has crossed `_OWNERSHIP_DEGRADED_ALLOW_TTL_SEC`.
    answer.cache.set(fallback_key, ["U_MEMBER"], timeout=0)
    assert answer.cache.get(fallback_key) is None  # sanity: it really is gone

    client = MagicMock()
    client.conversations_members.side_effect = SlackApiError(
        "boom", {"error": "internal_error"}
    )
    caplog.set_level(logging.WARNING)

    body = {
        "trigger_id": "T1",
        "user": {"id": "U_MEMBER"},
        "actions": [{"value": str(req.id)}],
    }
    answer.handle_answer_button(MagicMock(), body, client)

    client.views_open.assert_not_called()
    ephemeral_text = client.chat_postEphemeral.call_args.kwargs.get("text", "")
    assert "Попробуйте ещё раз" in ephemeral_text


def test_member_cache_ttl_has_jitter_within_expected_range(monkeypatch):
    """The member-cache TTL is 60 seconds plus or minus up to 15 seconds of
    jitter, preventing synchronized expiry and a thundering herd."""
    _team()
    client = MagicMock()
    client.conversations_members.return_value = {"members": ["U_MEMBER"]}

    captured_ttls: list[int] = []
    original_set = answer.cache.set

    def _spy_set(key, value, ttl=None, *a, **k):
        # Capture only the TTL for this handler's hot member cache
        # (`ownercheck:members:<channel>`, without `:fallback:`). Unrelated
        # `cache.set` calls from tests and signals share the default cache and
        # must not inflate this spy's count. The durable degraded-allow
        # snapshot (`ownercheck:members:fallback:<channel>`) is written after
        # every complete read and is intentionally excluded: it has a fixed
        # 15-minute TTL, so jitter does not apply to it.
        if isinstance(key, str) and key.startswith("ownercheck:members:") and "fallback" not in key:
            captured_ttls.append(ttl)
        return original_set(key, value, ttl, *a, **k)

    monkeypatch.setattr(answer.cache, "set", _spy_set)

    # Different channels produce different cache keys, avoiding reuse of one warm entry.
    for i in range(20):
        t = Team.objects.create(
            trigger=f"jit{i}", internal_channel_id=f"C_JITTER_{i}", created_by="t"
        )
        answer._user_in_internal_channel(client, t, "U_MEMBER")

    assert len(captured_ttls) == 20
    for ttl in captured_ttls:
        assert 45 <= ttl <= 75
    # Jitter actually varies; not all 20 values equal the base TTL.
    assert len(set(captured_ttls)) > 1
