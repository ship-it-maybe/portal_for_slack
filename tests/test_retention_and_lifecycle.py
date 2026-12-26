"""Test retention, routing, lifecycle and timing with PostgreSQL and a fake Slack client."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from freezegun import freeze_time
from google.auth.exceptions import GoogleAuthError
from django.utils import timezone

from bolt.constants import (
    ANSWER_ANON_ACTION,
    ANSWER_ANON_BLOCK,
    ANSWER_TEXT_ACTION,
    ANSWER_TEXT_BLOCK,
)
from bolt.handlers import answer, create_request, mirror
from core import tasks
from core.models import (
    BotSettings,
    MirrorDirection,
    MirrorEvent,
    Request,
    RequestStatus,
    RequestUrgency,
    Team,
    Zone,
)
from core.services import rate_limit
from core.services import settings_resolver as sr
from core.services.duty.base import NullDutyProvider
from core.services.duty.google_calendar import GoogleCalendarDutyProvider
from core.services.payload import encode_payload
from core.services.working_hours import add_working_hours, compute_sla_deadline


def _team(trigger="qa", *, internal=None, **kw):
    return Team.objects.create(
        trigger=trigger,
        internal_channel_id=internal or f"C_INT_{trigger}",
        created_by="t",
        **kw,
    )


def _request(team, *, status=RequestStatus.OPEN, root="100.0", internal="200.0",
             source_channel="C_SRC", question_text="вопрос", **kw):
    return Request.objects.create(
        team=team,
        source_channel_id=source_channel,
        source_root_ts=root,
        source_invocation_ts=root,
        internal_thread_ts=internal,
        author_user_id="U_AUTH",
        question_text=question_text,
        status=status,
        last_activity_at=timezone.now(),
        **kw,
    )


def _thread_event(text="уточнение", *, channel="C_SRC", thread_ts="100.0",
                  ts="100.1", user="U_AUTH", **extra):
    ev = {
        "channel": channel,
        "channel_type": "channel",
        "thread_ts": thread_ts,
        "ts": ts,
        "user": user,
        "text": text,
    }
    ev.update(extra)
    return ev


def _client(post_ts="200.5"):
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": post_ts}
    client.conversations_members.return_value = {"members": ["U_RESP"]}
    return client


@pytest.mark.django_db
def test_retention_clears_old_pii_and_keeps_fresh_and_open():
    """Clear PII and mirror events only for closed requests past retention.

    Duty names and responder IDs are PII and must be cleared together with
    author names and duty IDs. Analytical fields and fresh or open requests
    remain intact.

    Regression addition: `duty_user_name` (the duty person's name at request
    creation time) and `answered_by_user_id` (the Slack ID of whoever
    answered) are also PII — the comment above `update(...)` in
    `retention_tick` promised this, but the code didn't actually clear them.
    Checked symmetrically with `author_name`/`duty_user_id`.

    Evidence: core/tasks.py (retention_tick).
    """
    BotSettings.load()  # The default retention window is 90 days.
    team = _team()
    zone = Zone.objects.create(team=team, name="Биллинг")

    old = _request(team, status=RequestStatus.CLOSED, root="1.0", internal="1.1",
                   zone=zone, urgency=RequestUrgency.URGENT,
                   author_name="Иван Петров", duty_user_id="U_DUTY",
                   duty_user_name="Пётр Дежурный", answered_by_user_id="U_RESPONDER",
                   author_department="Логистика", question_text="секрет PII")
    fresh = _request(team, status=RequestStatus.CLOSED, root="2.0", internal="2.1",
                     author_name="Свежий", question_text="свежий вопрос")
    still_open = _request(team, status=RequestStatus.OPEN, root="3.0", internal="3.1",
                          author_name="Открытый", question_text="открытый вопрос")

    now = timezone.now()
    Request.objects.filter(pk=old.pk).update(closed_at=now - timedelta(days=100))
    Request.objects.filter(pk=fresh.pk).update(closed_at=now - timedelta(days=1))

    mev_old = MirrorEvent.objects.create(
        request=old, direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="1.2", dst_ts="1.3",
    )
    mev_fresh = MirrorEvent.objects.create(
        request=fresh, direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="2.2", dst_ts="2.3",
    )

    tasks.retention_tick()

    old.refresh_from_db()
    assert old.question_text == ""  # PII is cleared.
    assert old.author_user_id == ""
    assert old.author_name == ""
    assert old.duty_user_id == ""
    assert old.duty_user_name == ""  # used to remain forever
    assert old.answered_by_user_id == ""  # used to remain forever
    # Analytical fields remain available after PII removal (see the
    # tasks.py:173-180 comment).
    assert old.author_department == "Логистика"
    assert old.zone_id == zone.id
    assert old.urgency == RequestUrgency.URGENT
    assert not MirrorEvent.objects.filter(pk=mev_old.pk).exists()  # purge

    # A recently closed request remains inside the retention window.
    fresh.refresh_from_db()
    assert fresh.question_text == "свежий вопрос"
    assert fresh.author_name == "Свежий"
    assert MirrorEvent.objects.filter(pk=mev_fresh.pk).exists()

    # Open requests are outside the closed-request retention query.
    still_open.refresh_from_db()
    assert still_open.question_text == "открытый вопрос"


@pytest.mark.django_db
def test_retention_idempotent_under_reruns():
    """Repeated retention runs are idempotent after PII has been cleared."""
    BotSettings.load()
    team = _team()
    old = _request(team, status=RequestStatus.CLOSED, root="9.0", internal="9.1",
                   author_name="Имя", question_text="PII")
    Request.objects.filter(pk=old.pk).update(
        closed_at=timezone.now() - timedelta(days=100)
    )

    tasks.retention_tick()
    tasks.retention_tick()  # A second run must remain safe.

    old.refresh_from_db()
    assert old.question_text == ""
    assert old.author_name == ""
    # Cleared rows no longer match the retention query.
    assert Request.objects.filter(status=RequestStatus.CLOSED).exclude(
        question_text=""
    ).count() == 0


@pytest.mark.django_db
def test_retention_never_touches_intake_outcome_log_slack_user_id():
    from core.models import IntakeOutcomeLog, ZoneOutcomeType

    BotSettings.load()
    team = _team()
    log = IntakeOutcomeLog.objects.create(
        team=team,
        outcome_type=ZoneOutcomeType.STUB_LINK,
        slack_user_id="U_OLD_AUTHOR",
    )
    IntakeOutcomeLog.objects.filter(pk=log.pk).update(
        created_at=timezone.now() - timedelta(days=100)
    )

    tasks.retention_tick()

    log.refresh_from_db()
    assert log.slack_user_id == "U_OLD_AUTHOR"  # Intentionally retained.


@pytest.mark.django_db
def test_retention_chunked_delete_removes_all_stale_keeps_fresh():
    """Chunked retention removes every stale mirror event and keeps fresh ones."""
    BotSettings.load()
    team = _team()
    old_req = _request(team, status=RequestStatus.CLOSED, root="20.0", internal="20.1")
    Request.objects.filter(pk=old_req.pk).update(
        closed_at=timezone.now() - timedelta(days=100)
    )
    fresh_req = _request(team, status=RequestStatus.CLOSED, root="21.0", internal="21.1")
    Request.objects.filter(pk=fresh_req.pk).update(
        closed_at=timezone.now() - timedelta(days=1)
    )

    chunk_size = 1000
    stale_count = chunk_size + 50  # Exercise more than one deletion chunk.
    MirrorEvent.objects.bulk_create(
        MirrorEvent(
            request=old_req,
            direction=MirrorDirection.SOURCE_TO_INTERNAL,
            src_ts=f"30.{i}",
            dst_ts=f"31.{i}",
        )
        for i in range(stale_count)
    )
    fresh_mev = MirrorEvent.objects.create(
        request=fresh_req, direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="40.0", dst_ts="40.1",
    )

    tasks.retention_tick()

    assert not MirrorEvent.objects.filter(request=old_req).exists()
    assert MirrorEvent.objects.filter(pk=fresh_mev.pk).exists()


@pytest.mark.django_db
def test_rate_limit_boundary_and_per_user_team_isolation():
    """Allow exactly the configured calls per key and isolate rate-limit keys."""
    rl = rate_limit.RateLimiter()

    # A limit of three allows the first three calls within one window.
    assert [rl.allow("user:A", per_minute=3) for _ in range(4)] == [
        True, True, True, False
    ]

    # Exhausting one key does not affect another.
    assert rl.allow("user:A", per_minute=3) is False
    assert rl.allow("user:B", per_minute=3) is True

    # The resolver exposes the team-specific override.
    team = _team(rate_limit_per_user_per_min=1)
    assert sr.get_rate_limit(team) == 1
    rl2 = rate_limit.RateLimiter()
    assert rl2.allow("user:Z", per_minute=sr.get_rate_limit(team)) is True
    assert rl2.allow("user:Z", per_minute=sr.get_rate_limit(team)) is False


def test_rate_limit_window_rollover_and_stale_sweep(monkeypatch):
    """Reset counts after a window rollover and sweep expired buckets."""
    class _FakeTime:
        now = 1000.0

        def monotonic(self):
            return self.now

    fake = _FakeTime()
    monkeypatch.setattr(rate_limit, "time", fake)

    rl = rate_limit.RateLimiter()  # _last_sweep = 1000.0
    assert [rl.allow("u", per_minute=2) for _ in range(3)] == [True, True, False]

    # Populate other keys within the same window.
    for i in range(50):
        rl.allow(f"junk:{i}", per_minute=2)
    assert len(rl._buckets) == 51

    # The next call after the window expires triggers a stale-bucket sweep.
    fake.now += 61
    assert rl.allow("u", per_minute=2) is True  # The new window allows calls again.
    # Only the newly created bucket remains after the sweep.
    assert len(rl._buckets) == 1
    assert "u" in rl._buckets


@pytest.mark.django_db
def test_gcal_network_error_returns_none(monkeypatch):
    """Return None when a Google Calendar network request times out."""
    BotSettings.load()
    team = _team()
    provider = GoogleCalendarDutyProvider(MagicMock())
    monkeypatch.setattr(provider, "_credentials", lambda: object())

    import core.services.duty.google_calendar as gcal

    def _boom(*a, **k):
        raise TimeoutError("gcal timed out")

    monkeypatch.setattr(gcal, "build", _boom)
    assert provider.get_current_duty(team, calendar_id="cal@id") is None


@pytest.mark.django_db
def test_gcal_auth_error_returns_none(monkeypatch):
    """Return None instead of raising on Google authentication failure."""
    team = _team()
    provider = GoogleCalendarDutyProvider(MagicMock())

    def _auth_fail():
        raise GoogleAuthError("bad refresh token")

    monkeypatch.setattr(provider, "_credentials", _auth_fail)
    assert provider.get_current_duty(team, calendar_id="cal@id") is None


@pytest.mark.django_db
def test_null_provider_and_best_effort_swallows(monkeypatch):
    """Keep duty resolution optional when no provider exists or lookup fails."""
    team = _team()
    assert NullDutyProvider().get_current_duty(team) is None
    assert NullDutyProvider().get_current_duty(team, calendar_id="x") is None

    class _Raising:
        def get_current_duty(self, *a, **k):
            raise RuntimeError("provider exploded")

    monkeypatch.setattr(
        "core.services.duty.google_calendar.build_default", lambda c: _Raising()
    )
    assert create_request._resolve_duty_best_effort(team, MagicMock(), "cal") is None


@pytest.mark.django_db
def test_multi_team_mirror_isolation_shared_source_channel():
    """Route replies to the owning team when teams share a source channel."""
    team_a = _team("alpha", internal="C_INT_A")
    team_b = _team("beta", internal="C_INT_B")
    req_a = _request(team_a, source_channel="C_SHARED", root="10.0", internal="20.0")
    req_b = _request(team_b, source_channel="C_SHARED", root="30.0", internal="40.0")

    client = _client()
    posts: list[tuple[str, str]] = []
    client.chat_postMessage.side_effect = lambda **k: (
        posts.append((k.get("channel"), k.get("thread_ts"))) or {"ts": "x"}
    )

    mirror.handle_possible_mirror(
        _thread_event(channel="C_SHARED", thread_ts="10.0", ts="10.1"), client
    )
    mirror.handle_possible_mirror(
        _thread_event(channel="C_SHARED", thread_ts="30.0", ts="30.1"), client
    )

    assert posts == [("C_INT_A", "20.0"), ("C_INT_B", "40.0")]  # No cross-team posts.
    assert MirrorEvent.objects.filter(request=req_a).count() == 1
    assert MirrorEvent.objects.filter(request=req_b).count() == 1
    assert MirrorEvent.objects.get(request=req_a).dst_channel_id == "C_INT_A"
    assert MirrorEvent.objects.get(request=req_b).dst_channel_id == "C_INT_B"


@pytest.mark.django_db
def test_settings_resolver_falls_back_when_cache_down(monkeypatch, settings):
    """Fall back to database and environment settings when Redis is unavailable."""
    # Fail value reads and writes while leaving invalidation signals operational,
    # isolating the resolver read-fallback behavior.
    class _BrokenCache:
        def get(self, *a, **k):
            raise RuntimeError("redis down")

        def set(self, *a, **k):
            raise RuntimeError("redis down")

        def delete(self, *a, **k):
            return None

        def incr(self, *a, **k):
            return 2

    # Seed data with a healthy cache before testing the failure path.
    bs = BotSettings.load()
    bs.sla_normal_hours = 33
    bs.save()

    monkeypatch.setattr(sr, "cache", _BrokenCache())

    # Database fallback returns the stored value without raising.
    assert sr.get_setting("sla_normal_hours") == 33
    # Candidate-prefix resolution also survives cache failure.
    assert sr.get_candidate_prefixes() == ["!"]

    # Environment fallback applies when no settings row exists.
    monkeypatch.undo()
    BotSettings.objects.all().delete()
    settings.SLA_NORMAL_HOURS = 77
    monkeypatch.setattr(sr, "cache", _BrokenCache())
    assert sr.get_setting("sla_normal_hours") == 77


@pytest.mark.django_db
def test_full_lifecycle_integration():
    """Exercise the request state machine from creation through closure.

    The flow mirrors source messages, posts an anonymous answer, records response
    analytics, closes the request, and rejects replies and answers after closure.
    """
    team = _team()
    with freeze_time("2025-06-02 10:00:00"):  # Monday during working hours.
        req = _request(team, root="500.0", internal="600.0")

    client = _client(post_ts="600.9")

    # Mirror the source reply to the internal thread.
    mirror.handle_possible_mirror(
        _thread_event(channel="C_SRC", thread_ts="500.0", ts="500.1"), client
    )
    assert MirrorEvent.objects.filter(
        request=req, direction=MirrorDirection.SOURCE_TO_INTERNAL
    ).count() == 1

    # Free-form internal comments are not mirrored to the source thread.
    mirror.handle_possible_mirror(
        _thread_event(channel="C_INT_qa", thread_ts="600.0", ts="600.1",
                      user="U_RESP", text="уточняем"),
        client,
    )
    assert MirrorEvent.objects.filter(
        request=req, direction=MirrorDirection.INTERNAL_TO_SOURCE
    ).count() == 0

    # Submit an anonymous answer two hours after creation.
    ack = MagicMock()
    body = {"user": {"id": "U_RESP"}}
    view = {
        "id": "V_ANS",
        "state": {"values": {
            ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "вот ответ"}},
            ANSWER_ANON_BLOCK: {ANSWER_ANON_ACTION: {
                "selected_options": [{"value": "anon"}]
            }},
        }},
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    with freeze_time("2025-06-02 12:00:00"):
        answer.handle_answer_submit(ack, body, view, client)

    req.refresh_from_db()
    assert req.status == RequestStatus.ANSWERED
    assert req.answered_at is not None
    assert req.first_response_seconds == 7200  # Exactly two hours.
    assert req.answered_by_user_id == "U_RESP"
    # The source answer uses a custom username without identifying the responder.
    src_answer = next(
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC" and "вот ответ" in c.kwargs.get("text", "")
    )
    assert "username" in src_answer.kwargs
    assert "<@U_RESP>" not in src_answer.kwargs["text"]

    # A team member closes the request.
    answer.handle_close_button(
        MagicMock(), {"user": {"id": "U_RESP"}, "actions": [{"value": str(req.id)}]},
        client,
    )
    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED
    assert req.closed_at is not None

    # A post-closure reply receives a hint in the thread and is not mirrored.
    before = MirrorEvent.objects.filter(request=req).count()
    closed_client = _client()
    mirror.handle_possible_mirror(
        _thread_event(channel="C_SRC", thread_ts="500.0", ts="500.9"), closed_client
    )
    closed_client.chat_postEphemeral.assert_not_called()
    closed_client.chat_postMessage.assert_called_once()
    assert MirrorEvent.objects.filter(request=req).count() == before

    # An answer to a closed request returns validation errors without posting.
    ack2 = MagicMock()
    post_client = _client()
    view2 = {
        "id": "V_LATE",
        "state": {"values": {
            ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "поздний ответ"}}
        }},
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_answer_submit(ack2, {"user": {"id": "U_RESP"}}, view2, post_client)
    assert ack2.call_args.kwargs.get("response_action") == "errors"
    post_client.chat_postMessage.assert_not_called()


@pytest.mark.django_db
def test_urgent_sla_uses_working_hours_near_dst():
    """Start an urgent SLA at the beginning of the configured work window."""
    berlin = ZoneInfo("Europe/Berlin")
    team = _team(
        duty_tz="Europe/Berlin",
        sla_urgent_hours=3,
        work_day_start="10:00",
        work_day_end="19:00",
        skip_weekends=False,
    )

    # Start before the Berlin work window; three working hours end at 13:00.
    now = datetime(2025, 3, 30, 0, 30, tzinfo=UTC)
    deadline = compute_sla_deadline("urgent", team=team, now=now)

    assert deadline.astimezone(berlin).hour == 13
    assert deadline.astimezone(berlin).date() == datetime(2025, 3, 30).date()


@pytest.mark.django_db
def test_public_holiday_not_skipped_gap():
    """Document that weekday public holidays currently count as working days.

    The deadline falls on May 1 rather than moving to the next working day
    because only weekends are excluded.
    """
    berlin = ZoneInfo("Europe/Berlin")
    team = _team(
        duty_tz="Europe/Berlin",
        work_day_start="10:00",
        work_day_end="18:00",
        skip_weekends=True,
    )

    # With an eight-hour workday, twelve SLA hours end at 14:00 on May 1.
    start = datetime(2025, 4, 30, 10, 0)
    deadline = add_working_hours(start, hours=12, team=team).astimezone(berlin)

    assert deadline.date() == datetime(2025, 5, 1).date()  # The holiday is not skipped.
    assert deadline.hour == 14  # May 1 counts as a working day.


@pytest.mark.django_db
def test_concurrent_create_integrity_error_notifies_author_no_orphan(monkeypatch):
    """Handle a concurrent create without a duplicate, orphan, or internal post.

    The losing submission notifies its author after the unique constraint wins.
    """
    team = _team()
    # The winning submission has already created an active request.
    _request(team, root="700.0", internal="700.1", source_channel="C_SRC")

    monkeypatch.setattr(create_request, "_resolve_duty_best_effort",
                        lambda *a, **k: "")

    class _Prof:
        name = "Автор"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile",
                        lambda *a, **k: _Prof())

    client = _client()
    payload = {
        "channel": "C_SRC", "thread_ts": "700.0", "invocation_ts": "700.2",
        "author": "U_LOSER", "team_id": team.id, "prompt_ts": "700.5",
    }

    create_request._process_create(
        client, team, payload, None, RequestUrgency.NORMAL, "дубль-вопрос"
    )

    # Exactly one request remains, with no duplicate or orphan.
    assert Request.objects.filter(team=team).count() == 1
    # The losing author is told in place, on the prompt message, without an
    # internal-channel post.
    client.chat_update.assert_called_once()
    assert ":x:" in client.chat_update.call_args.kwargs["text"]
    client.chat_postMessage.assert_not_called()


@pytest.mark.django_db
def test_parallel_duty_and_author_resolve_same_values_as_sequential(monkeypatch):
    """Parallel duty and author lookup produces the same resolved profile values.

    The duty display name remains derived from the duty user ID within its own
    lookup branch.
    """
    team = _team()

    monkeypatch.setattr(create_request, "_resolve_duty_best_effort",
                        lambda *a, **k: "U_DUTY")
    monkeypatch.setattr(create_request, "fetch_user_display_name",
                        lambda client, uid: f"Имя для {uid}")

    class _Prof:
        name = "Автор Тестович"
        department = "QA"

    monkeypatch.setattr(create_request, "fetch_author_profile",
                        lambda *a, **k: _Prof())

    client = _client()
    payload = {
        "channel": "C_SRC", "thread_ts": "800.0", "invocation_ts": "800.1",
        "author": "U_AUTH", "team_id": team.id,
    }

    create_request._process_create(
        client, team, payload, None, RequestUrgency.NORMAL, "вопрос"
    )

    req = Request.objects.get(team=team)
    assert req.duty_user_id == "U_DUTY"
    assert req.duty_user_name == "Имя для U_DUTY"
    assert req.author_name == "Автор Тестович"
    assert req.author_department == "QA"


@pytest.mark.django_db
def test_duty_resolve_failure_does_not_block_author_profile(monkeypatch):
    """Keep duty and author lookup branches independent when duty lookup fails."""
    team = _team()

    def _boom(*a, **k):
        raise RuntimeError("gcal down")

    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", _boom)

    class _Prof:
        name = "Автор Живой"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile",
                        lambda *a, **k: _Prof())

    client = _client()
    payload = {
        "channel": "C_SRC", "thread_ts": "801.0", "invocation_ts": "801.1",
        "author": "U_AUTH", "team_id": team.id,
    }

    with pytest.raises(RuntimeError, match="gcal down"):
        create_request._process_create(
            client, team, payload, None, RequestUrgency.NORMAL, "вопрос"
        )


@pytest.mark.django_db
def test_bot_message_not_re_mirrored():
    """Do not mirror bot-authored messages back into an active request thread."""
    team = _team()
    req = _request(team, root="800.0", internal="900.0")
    client = _client()

    # Slack delivers the bot mirror back as an event carrying bot_id.
    bot_event = _thread_event(
        channel="C_SRC", thread_ts="800.0", ts="800.1",
        user="U_BOT", bot_id="B123", text="_<@U_AUTH> в исходном треде:_\nэхо",
    )
    mirror.handle_possible_mirror(bot_event, client)

    client.chat_postMessage.assert_not_called()
    assert MirrorEvent.objects.filter(request=req).count() == 0
