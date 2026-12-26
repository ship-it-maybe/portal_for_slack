"""Reopening a request starts a new resolution period."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.utils import timezone
from freezegun import freeze_time

from bolt.handlers import answer, mirror
from core.models import (
    Request,
    RequestEpisode,
    RequestEpisodeKind,
    RequestStatus,
    RequestUrgency,
    Team,
)

pytestmark = pytest.mark.django_db

_NOTICE_TS = "500.9"


def _team():
    return Team.objects.create(
        trigger="reopen", internal_channel_id="C_INT", created_by="t"
    )


def _closed_request(team, **kw):
    defaults = dict(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        question_text="вопрос",
        status=RequestStatus.CLOSED,
        urgency=RequestUrgency.NORMAL,
        last_activity_at=timezone.now(),
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def _reopen_body(req, user="U_TEAM"):
    return {
        "user": {"id": user},
        "actions": [{"value": str(req.id)}],
        "container": {
            "type": "message",
            "channel_id": "C_SRC",
            "message_ts": _NOTICE_TS,
            "thread_ts": "100.0",
        },
    }


def _patch_membership(monkeypatch):
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)


def test_closed_notice_coordinates_are_remembered_when_posted():
    """Without the message ts there is nothing to delete later — the request
    only remembered *that* a notice was sent, never *which* message it was."""
    team = _team()
    req = _closed_request(team)
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": _NOTICE_TS}

    mirror.handle_possible_mirror(
        {
            "channel": "C_SRC",
            "channel_type": "channel",
            "thread_ts": "100.0",
            "ts": "100.5",
            "user": "U_AUTH",
            "text": "всё ещё нужна помощь",
        },
        client,
    )

    req.refresh_from_db()
    assert req.closed_notice_ts == _NOTICE_TS
    assert req.closed_notice_channel_id == "C_SRC"


def test_reopen_removes_the_notice_from_the_thread(monkeypatch):
    _patch_membership(monkeypatch)
    team = _team()
    req = _closed_request(
        team, closed_notice_channel_id="C_SRC", closed_notice_ts=_NOTICE_TS
    )
    client = MagicMock()

    answer.handle_reopen_button(MagicMock(), _reopen_body(req), client)

    client.chat_delete.assert_called_once()
    kwargs = client.chat_delete.call_args.kwargs
    assert kwargs["channel"] == "C_SRC"
    assert kwargs["ts"] == _NOTICE_TS

    req.refresh_from_db()
    assert req.closed_notice_ts == "", "a stale ts must not be deleted twice"


def test_reopen_recomputes_the_deadline_from_now(monkeypatch):
    _patch_membership(monkeypatch)
    team = _team()
    # Monday 12:00 UTC — inside the default 10-19 working window.
    with freeze_time("2026-04-20 12:00:00", tz_offset=0):
        stale = timezone.now() - timedelta(days=2)
        req = _closed_request(team, sla_deadline=stale, sla_breach_notified_at=stale)
        client = MagicMock()

        answer.handle_reopen_button(MagicMock(), _reopen_body(req), client)

        req.refresh_from_db()
        assert req.sla_deadline is not None
        assert req.sla_deadline > timezone.now(), "the deadline must be ahead, not behind"


def test_reopen_clears_the_breach_flag_so_the_clock_can_ring_again(monkeypatch):
    """`sla_tick` filters on `sla_breach_notified_at__isnull=True`. Left set
    from the previous period, it silently takes the request off the clock."""
    _patch_membership(monkeypatch)
    team = _team()
    stale = timezone.now() - timedelta(days=2)
    req = _closed_request(team, sla_deadline=stale, sla_breach_notified_at=stale)
    client = MagicMock()

    answer.handle_reopen_button(MagicMock(), _reopen_body(req), client)

    req.refresh_from_db()
    assert req.sla_breach_notified_at is None


def test_reopen_appends_an_episode_and_leaves_the_first_one_intact(monkeypatch):
    _patch_membership(monkeypatch)
    team = _team()
    first_deadline = timezone.now() - timedelta(days=2)
    req = _closed_request(team, sla_deadline=first_deadline)
    RequestEpisode.objects.create(
        request=req,
        seq=1,
        kind=RequestEpisodeKind.INITIAL,
        started_at=first_deadline - timedelta(hours=4),
        sla_deadline=first_deadline,
    )
    client = MagicMock()

    answer.handle_reopen_button(MagicMock(), _reopen_body(req), client)

    episodes = list(RequestEpisode.objects.filter(request=req).order_by("seq"))
    assert [e.seq for e in episodes] == [1, 2]

    initial, reopened = episodes
    assert initial.kind == RequestEpisodeKind.INITIAL
    assert initial.sla_deadline == first_deadline, "the first record must not be rewritten"
    assert initial.ended_at is not None, "the first period is over"

    assert reopened.kind == RequestEpisodeKind.REOPEN
    assert reopened.actor_user_id == "U_TEAM"
    assert reopened.ended_at is None
    req.refresh_from_db()
    assert reopened.sla_deadline == req.sla_deadline


def test_creating_a_request_opens_the_first_episode(monkeypatch):
    from bolt.handlers import create_request

    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *a, **k: "")

    class _Prof:
        name = "Иван"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    team = _team()
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.0"}

    create_request._process_create(
        client,
        team,
        {
            "channel": "C_SRC",
            "thread_ts": "100.0",
            "invocation_ts": "100.0",
            "author": "U_AUTH",
            "team_id": team.id,
            "prompt_ts": "100.5",
        },
        None,
        RequestUrgency.NORMAL,
        "вопрос",
    )

    req = Request.objects.get(team=team)
    episode = RequestEpisode.objects.get(request=req)
    assert episode.seq == 1
    assert episode.kind == RequestEpisodeKind.INITIAL
    assert episode.sla_deadline == req.sla_deadline


def test_retention_clears_the_reopener_slack_id_but_keeps_the_history():
    """`actor_user_id` is the same class of PII as `duty_user_id`, which
    retention already clears. The periods themselves stay: deadlines and
    timestamps are anonymous and carry the analytics value."""
    from core.tasks import retention_tick

    team = _team()
    old = timezone.now() - timedelta(days=400)
    req = _closed_request(team, closed_at=old, question_text="секрет")
    RequestEpisode.objects.create(
        request=req,
        seq=1,
        kind=RequestEpisodeKind.REOPEN,
        started_at=old,
        actor_user_id="U_SOMEBODY",
    )

    retention_tick()

    episode = RequestEpisode.objects.get(request=req)
    assert episode.actor_user_id == ""
    assert episode.started_at == old, "the period itself must survive retention"


def test_closing_ends_the_open_episode(monkeypatch):
    _patch_membership(monkeypatch)
    team = _team()
    req = _closed_request(team, status=RequestStatus.OPEN, closed_at=None)
    RequestEpisode.objects.create(
        request=req,
        seq=1,
        kind=RequestEpisodeKind.INITIAL,
        started_at=timezone.now() - timedelta(hours=1),
        sla_deadline=req.sla_deadline,
    )
    client = MagicMock()

    answer.handle_close_button(
        MagicMock(),
        {"user": {"id": "U_TEAM"}, "actions": [{"value": str(req.id)}]},
        client,
    )

    episode = RequestEpisode.objects.get(request=req)
    assert episode.ended_at is not None
    assert episode.end_reason == "closed"
