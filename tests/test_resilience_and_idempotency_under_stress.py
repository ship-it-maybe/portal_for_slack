"""Acceptance tests for resilience and idempotency under operational stress.

Concurrency uses real threads and `threading.Barrier`; transactional database
marks expose PostgreSQL row-locking and integrity behavior. Slack calls remain
mocked while the tests cover duplicate delivery, concurrent submissions,
interrupted creation, out-of-order events, transient Slack failures, and routing
at moderate scale.
"""

from __future__ import annotations

import threading
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.db import connection
from django.utils import timezone
from slack_sdk.errors import SlackApiError

from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK
from bolt.handlers import answer, create_request, mirror, trigger_message
from core.services import mirror_pipeline
from core.models import (
    MirrorDirection,
    MirrorEvent,
    ProcessedEvent,
    Request,
    RequestStatus,
    Team,
)
from core.services.idempotency import make_event_key
from core.services.payload import encode_payload


def _team(trigger="qa", *, channel_suffix=None):
    suffix = channel_suffix or trigger
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{suffix}", created_by="t"
    )


def _request(team, *, status=RequestStatus.OPEN, root="100.0", internal="200.0",
             source_channel="C_SRC"):
    return Request.objects.create(
        team=team,
        source_channel_id=source_channel,
        source_root_ts=root,
        source_invocation_ts=root,
        internal_thread_ts=internal,
        author_user_id="U_AUTH",
        question_text="вопрос",
        status=status,
        last_activity_at=timezone.now(),
    )


def _thread_event(text="уточнение", *, channel="C_SRC", thread_ts="100.0", ts="100.1",
                  user="U_AUTH"):
    return {
        "channel": channel,
        "channel_type": "channel",
        "thread_ts": thread_ts,
        "ts": ts,
        "user": user,
        "text": text,
    }


def _answer_view(req, *, text="ответ", view_id="V1"):
    return {
        "id": view_id,
        "state": {"values": {ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": text}}}},
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }


def _client(post_ts="200.5"):
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": post_ts}
    client.conversations_members.return_value = {"members": ["U_RESP"]}
    return client


def _source_post_count(client, source_channel="C_SRC"):
    """Count posts to the source channel that deliver an answer to its author."""
    return sum(
        1
        for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == source_channel
    )


def _run_concurrently(target, n):
    """Run `target(i)` concurrently behind a barrier and return all errors."""
    barrier = threading.Barrier(n)
    errors: list[BaseException] = []

    def wrapper(i):
        try:
            barrier.wait()
            target(i)
        except BaseException as exc:  # noqa: BLE001 - retain for assertion
            errors.append(exc)
        finally:
            connection.close()  # explicitly release each thread-local connection

    threads = [threading.Thread(target=wrapper, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return errors


@pytest.mark.django_db
def test_a1_triple_trigger_delivery_prompts_once():
    """Three deliveries of one trigger create one prompt and one processed event."""
    _team(trigger="helpdesk")
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "55.6"}
    event = {
        "channel": "C_SRC", "channel_type": "channel",
        "ts": "55.5", "user": "U_X", "text": "!helpdesk помоги",
    }

    for _ in range(3):  # three webhook deliveries of the same message
        assert trigger_message.handle_message(event, client) is True

    assert client.chat_postMessage.call_count == 1
    key = make_event_key("C_SRC", "55.5", kind="trigger")
    assert ProcessedEvent.objects.filter(event_key=key).count() == 1


@pytest.mark.django_db
def test_a1_triple_mirror_delivery_posts_once():
    """Three deliveries of one approved reply produce one post and mirror event."""
    team = _team()
    req = _request(team)
    client = _client()

    for _ in range(3):  # three deliveries with the same source timestamp
        mirror.handle_possible_mirror(_thread_event(), client)

    assert client.chat_postMessage.call_count == 1
    assert MirrorEvent.objects.filter(request=req).count() == 1


@pytest.mark.django_db(transaction=True)
def test_a2_concurrent_same_submit_published_once():
    """Two threads delivering one view submission publish exactly one answer.

    The request reaches ANSWERED without surfacing a race error.
    """
    team = _team()
    req = _request(team)
    client = _client(post_ts="1")
    ack = MagicMock()
    body = {"user": {"id": "U_RESP"}}
    view = _answer_view(req, view_id="V_SAME")

    errors = _run_concurrently(
        lambda _i: answer.handle_answer_submit(ack, body, view, client), n=2
    )

    assert errors == []  # the race does not surface exceptions
    assert _source_post_count(client) == 1  # the answer is published once
    req.refresh_from_db()
    assert req.status == RequestStatus.ANSWERED
    assert ProcessedEvent.objects.filter(event_key="answer:view:V_SAME").count() == 1


@pytest.mark.django_db
def test_a2_distinct_submits_both_publish_documented():
    """Distinct view submissions both publish as legitimate follow-up answers.

    Idempotency deduplicates only repeated delivery of the same view ID.
    """
    team = _team()
    req = _request(team)
    client = _client(post_ts="1")
    ack = MagicMock()
    body = {"user": {"id": "U_RESP"}}

    answer.handle_answer_submit(ack, body, _answer_view(req, view_id="V1"), client)
    answer.handle_answer_submit(ack, body, _answer_view(req, view_id="V2"), client)

    # Two distinct view IDs intentionally produce two published answers.
    assert _source_post_count(client) == 2


@pytest.mark.django_db
def test_a3_orphan_reclaimed_and_routing_intact():
    """Reclaim a stale open request whose internal thread was never persisted.

    A replacement request in the same source thread must route normally and
    produce exactly one mirror mapping.
    """
    team = _team()
    # Simulate a crash after creation but before saving the internal timestamp.
    orphan = _request(team, internal="", root="900.0", source_channel="C_SRC")
    # Backdate beyond the grace period because auto_now_add ignores create input.
    Request.objects.filter(pk=orphan.pk).update(
        created_at=timezone.now() - timedelta(seconds=200)
    )

    create_request._reclaim_orphans(team, "C_SRC", "900.0")

    assert not Request.objects.filter(pk=orphan.pk).exists()  # orphan reclaimed

    # A fresh process can now create a valid request in the same source thread.
    fresh = _request(team, internal="950.0", root="900.0", source_channel="C_SRC")
    client = _client()
    mirror.handle_possible_mirror(
        _thread_event(thread_ts="900.0", ts="900.1"), client
    )

    mevs = MirrorEvent.objects.filter(request=fresh)
    assert mevs.count() == 1  # exactly one mapping
    assert client.chat_postMessage.call_args.kwargs["thread_ts"] == "950.0"


@pytest.mark.django_db
def test_a4_reply_before_parent_is_noop():
    """Ignore a reply that arrives before its request exists.

    The event produces no Slack post, phantom mirror row, or exception.
    """
    _team()  # the team exists, but its thread has no request yet
    client = _client()

    mirror.handle_possible_mirror(_thread_event(thread_ts="404.0", ts="404.1"), client)

    client.chat_postMessage.assert_not_called()
    assert MirrorEvent.objects.count() == 0


@pytest.mark.django_db
def test_a5_failed_post_releases_reservation_then_retry_posts_once():
    """Keep a failed post reservation pending and deliver it once on retry."""
    from core.services.mirror_pipeline import run_deliver_mirror

    team = _team()
    req = _request(team)
    client = MagicMock()
    event = _thread_event()
    client.chat_postMessage.side_effect = [
        SlackApiError("ratelimited", {"error": "ratelimited"}),
        {"ts": "200.9"},
    ]

    with patch.object(mirror_pipeline, "schedule_deliver_mirror"):
        mirror.handle_possible_mirror(event, client)

    assert MirrorEvent.objects.filter(request=req).count() == 1

    mev = MirrorEvent.objects.get(request=req)
    run_deliver_mirror(mev.id, client, event_fallback=event)

    mevs = MirrorEvent.objects.filter(request=req)
    assert mevs.count() == 1  # one reservation remains and nothing is lost
    assert mevs.first().dst_ts == "200.9"
    assert client.chat_postMessage.call_count == 2  # one failure and one success


@pytest.mark.django_db
def test_a5_retry_handlers_wired_on_client():
    """Configure Slack retries for rate limits, server errors, and network faults."""
    from slack_sdk.http_retry.builtin_handlers import (
        ConnectionErrorRetryHandler,
        RateLimitErrorRetryHandler,
        ServerErrorRetryHandler,
    )
    from slack_sdk.web import WebClient

    from core.slack_retry import configure_slack_retries

    client = WebClient(token="xoxb-test")
    configure_slack_retries(client)

    present = {type(h) for h in client.retry_handlers}
    assert ConnectionErrorRetryHandler in present
    assert ServerErrorRetryHandler in present
    assert RateLimitErrorRetryHandler in present

    # Repeated configuration must not add duplicate handlers.
    before = len(client.retry_handlers)
    configure_slack_retries(client)
    assert len(client.retry_handlers) == before


@pytest.mark.django_db(transaction=True)
def test_a6_scale_mappings_preserved_and_routed_correctly():
    """Preserve mappings while creating requests concurrently and reloading state.

    Each reply must stay attached to its own request and internal thread.
    """
    N = 60  # deterministic moderate scale
    team = _team()

    def make(i):
        Request.objects.create(
            team=team,
            source_channel_id="C_SRC",
            source_root_ts=f"7{i:04d}.0",
            source_invocation_ts=f"7{i:04d}.0",
            internal_thread_ts=f"8{i:04d}.0",
            author_user_id="U_AUTH",
            question_text=f"q{i}",
            status=RequestStatus.OPEN,
            last_activity_at=timezone.now(),
        )

    errors = _run_concurrently(make, n=N)
    assert errors == []
    assert Request.objects.filter(team=team).count() == N

    # Mark a subset answered; both open and answered requests still accept replies.
    answered_ids = set()
    for req in Request.objects.filter(team=team).order_by("id")[:10]:
        req.status = RequestStatus.ANSWERED
        req.save(update_fields=["status"])
        answered_ids.add(req.id)

    # Simulate a process restart by reloading all objects from the database.
    requests = list(Request.objects.filter(team=team).order_by("id"))

    client = _client()
    # Every reply targets its request's own internal thread timestamp.
    posted_thread_ts: list[str] = []

    def _record(**kwargs):
        posted_thread_ts.append(kwargs.get("thread_ts"))
        return {"ts": "999.9"}

    client.chat_postMessage.side_effect = _record

    for req in requests:  # deterministic sequential reply delivery
        mirror.handle_possible_mirror(
            _thread_event(thread_ts=req.source_root_ts, ts=f"{req.source_root_ts}1"),
            client,
        )

    # Every open or answered request receives exactly one mapping.
    assert MirrorEvent.objects.count() == N
    for req in requests:
        mevs = MirrorEvent.objects.filter(request=req)
        assert mevs.count() == 1, f"req {req.id} mapping lost/duplicated"
        mev = mevs.first()
        # The source timestamp remains derived from this request's source root.
        assert mev.src_ts == f"{req.source_root_ts}1"
        assert mev.direction == MirrorDirection.SOURCE_TO_INTERNAL

    # No reply is sent to another request's internal thread.
    assert sorted(posted_thread_ts) == sorted(r.internal_thread_ts for r in requests)
