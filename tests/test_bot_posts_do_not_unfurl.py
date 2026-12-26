"""Bot messages keep link previews off."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.utils import timezone
from freezegun import freeze_time

from core.models import Request, RequestStatus, RequestUrgency, Team
from core.tasks import auto_close_tick, sla_tick

pytestmark = pytest.mark.django_db


def _team(**kw):
    defaults = dict(trigger="unfurl", internal_channel_id="C_INT", created_by="t")
    defaults.update(kw)
    return Team.objects.create(**defaults)


def _request(team, **kw):
    defaults = dict(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="200.2",
        source_invocation_ts="200.2",
        internal_thread_ts="300.3",
        author_user_id="U_AUTH",
        question_text="q",
        status=RequestStatus.OPEN,
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def _assert_no_unfurl(call, label):
    assert call.kwargs.get("unfurl_links") is False, f"{label}: unfurl_links must be off"
    assert call.kwargs.get("unfurl_media") is False, f"{label}: unfurl_media must be off"


def test_sla_breach_ping_does_not_unfurl_the_duty_profile_link(monkeypatch):
    mock_slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team = _team()
    with freeze_time("2026-04-20 12:00:00", tz_offset=0):
        _request(
            team,
            urgency=RequestUrgency.NORMAL,
            sla_deadline=timezone.now() - timedelta(hours=1),
            duty_user_id="U0TESTDUTY",
            duty_user_name="Duty Person",
        )
        sla_tick()

    assert mock_slack.chat_postMessage.call_args_list, "the tick must have posted"
    for call in mock_slack.chat_postMessage.call_args_list:
        _assert_no_unfurl(call, "sla_tick")


def test_auto_close_notice_does_not_unfurl(monkeypatch):
    mock_slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team = _team(auto_close_hours=1)
    with freeze_time("2026-04-20 12:00:00", tz_offset=0):
        _request(
            team,
            status=RequestStatus.ANSWERED,
            answered_at=timezone.now() - timedelta(hours=5),
            last_activity_at=timezone.now() - timedelta(hours=5),
        )
        auto_close_tick()

    posts = [
        c for c in mock_slack.chat_postMessage.call_args_list
        if "#" in (c.kwargs.get("text") or "")
    ]
    assert posts, "auto-close must announce itself"
    for call in posts:
        _assert_no_unfurl(call, "auto_close_tick")


def test_duty_ping_on_create_does_not_unfurl(monkeypatch):
    from bolt.handlers import create_request

    monkeypatch.setattr(
        create_request, "_resolve_duty_best_effort", lambda *a, **k: "U0TESTDUTY"
    )
    monkeypatch.setattr(
        create_request, "fetch_user_display_name", lambda *a, **k: "Дежурный"
    )

    class _Prof:
        name = "Иван"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    team = _team()
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "300.3"}

    create_request._process_create(
        client,
        team,
        {
            "channel": "C_SRC",
            "thread_ts": "200.2",
            "invocation_ts": "200.2",
            "author": "U_AUTH",
            "team_id": team.id,
            "prompt_ts": "200.5",
        },
        None,
        RequestUrgency.NORMAL,
        "вопрос",
    )

    pings = [
        c for c in client.chat_postMessage.call_args_list
        if ":eyes:" in (c.kwargs.get("text") or "")
    ]
    assert pings, "the duty officer must be pinged"
    for call in pings:
        _assert_no_unfurl(call, "duty ping")
