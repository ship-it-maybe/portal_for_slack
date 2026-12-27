"""Bot language in periodic Celery tasks (core/tasks.py).

`localized` (bolt/listeners.py) only activates the language on Slack
handlers; periodic tasks (`deliver_mirror`, `sla_tick`, `auto_close_tick`,
`reclaim_mirror_reservations_tick`) bypass it and must activate the language
themselves via `bot_language`/`bot_language(team)` — otherwise translated
text always goes out in `LANGUAGE_CODE`, ignoring the team's language setting.

Critically: `deliver_mirror` is tested NOT via `MIRROR_DELIVER_SYNC=1` (that
path calls `run_deliver_mirror` from inside an already-wrapped Slack handler
and masks exactly this gap — which is how it went unnoticed in the first
place). The test calls `core.tasks.deliver_mirror(...)` directly — this is
the actual code the production async Celery worker executes.

Evidence: core/tasks.py (deliver_mirror, sla_tick, auto_close_tick,
reclaim_mirror_reservations_tick), core/services/i18n.py (bot_language).
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone
from freezegun import freeze_time
from slack_sdk.web import WebClient as SdkWebClient

from core.models import (
    BotSettings,
    MirrorDirection,
    MirrorEvent,
    MirrorFilesStatus,
    MirrorTextStatus,
    Request,
    RequestStatus,
    RequestUrgency,
    Team,
)
from core.tasks import auto_close_tick, deliver_mirror, reclaim_mirror_reservations_tick, sla_tick

pytestmark = pytest.mark.django_db


def _team(**kw):
    defaults = dict(trigger="tl", internal_channel_id="C_INT", created_by="t")
    defaults.update(kw)
    return Team.objects.create(**defaults)


def _request(team, **kw):
    defaults = dict(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        question_text="q",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def test_deliver_mirror_async_task_uses_team_language(monkeypatch):
    """Production path: Celery `deliver_mirror(mirror_event_id)` directly,
    WITHOUT `MIRROR_DELIVER_SYNC` and with no active Slack handler wrapping
    it — exactly what the worker actually executes. A long source-message
    text triggers the translated truncation suffix
    (`core/services/mirror_format.py`); a team with `language=en` should get
    it in English, not `LANGUAGE_CODE` (ru)."""
    mock_slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team_en = _team(trigger="tlen", internal_channel_id="C_INT_EN", language="en")
    req_en = _request(team_en, source_root_ts="100.0", source_invocation_ts="100.0")
    long_text = "x" * 3000
    mev_en = MirrorEvent.objects.create(
        request=req_en,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=req_en.team_channel_id,
        text_status=MirrorTextStatus.PENDING,
        files_status=MirrorFilesStatus.SKIPPED,
    )
    client_en = SdkWebClient(token="xoxb-test")
    client_en.conversations_replies = MagicMock(  # type: ignore[method-assign]
        return_value={"messages": [{"ts": "100.1", "text": long_text, "user": "U1"}]}
    )
    client_en.chat_postMessage = MagicMock(return_value={"ts": "300.1"})  # type: ignore[method-assign]
    monkeypatch.setattr("core.tasks.slack_client", client_en)

    deliver_mirror(mev_en.id)

    posted_text = client_en.chat_postMessage.call_args.kwargs["text"]
    assert " … (truncated, full text in the source message)" in posted_text
    assert "обрезано" not in posted_text

    # Control: a Russian team on the same path and the same task gets the
    # Russian suffix. The language is set on the team rather than inherited
    # from the global fallback — the fallback is English (what a clean clone
    # gets), and this test is about the team setting winning.
    team_ru = _team(trigger="tlru", internal_channel_id="C_INT_RU", language="ru")
    req_ru = _request(team_ru, source_root_ts="101.0", source_invocation_ts="101.0")
    mev_ru = MirrorEvent.objects.create(
        request=req_ru,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="101.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=req_ru.team_channel_id,
        text_status=MirrorTextStatus.PENDING,
        files_status=MirrorFilesStatus.SKIPPED,
    )
    client_ru = SdkWebClient(token="xoxb-test")
    client_ru.conversations_replies = MagicMock(  # type: ignore[method-assign]
        return_value={"messages": [{"ts": "101.1", "text": long_text, "user": "U1"}]}
    )
    client_ru.chat_postMessage = MagicMock(return_value={"ts": "300.2"})  # type: ignore[method-assign]
    monkeypatch.setattr("core.tasks.slack_client", client_ru)

    deliver_mirror(mev_ru.id)

    posted_text_ru = client_ru.chat_postMessage.call_args.kwargs["text"]
    assert " … (обрезано, полностью — в исходном сообщении)" in posted_text_ru


def test_sla_tick_uses_team_language(monkeypatch):
    """`sla_tick` iterates over requests of different teams in a row — the
    language is activated per-request (`bot_language(req.team)`), not once globally."""
    mock_slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team = _team(language="en")
    with freeze_time("2026-04-20 12:00:00", tz_offset=0):
        past = timezone.now() - timedelta(hours=1)
        req = Request.objects.create(
            team=team,
            source_channel_id="C_SRC",
            source_root_ts="200.2",
            source_invocation_ts="200.2",
            author_user_id="U1",
            question_text="q",
            status=RequestStatus.OPEN,
            urgency=RequestUrgency.URGENT,
            sla_deadline=past,
            internal_thread_ts="300.3",
        )

        sla_tick()

    internal_call = next(
        c for c in mock_slack.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_INT"
    )
    text = internal_call.kwargs["text"]
    assert f":rotating_light: SLA #{req.id} (urgent). the team." == text
    assert "срочный" not in text and "команда" not in text


def test_auto_close_tick_uses_team_language(monkeypatch):
    """`auto_close_tick` was already per-team in the outer loop — the
    language is activated around posting the card/notice for that same team."""
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    bs = BotSettings.load()
    bs.auto_close_hours = 1
    bs.save()

    team = _team(language="en", auto_close_unanswered=True)
    now = timezone.now()
    old = now - timedelta(hours=10)
    req = _request(team, source_root_ts="1.1", internal_thread_ts="200.1")
    Request.objects.filter(pk=req.pk).update(created_at=old, last_activity_at=old)

    mock_slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    auto_close_tick()

    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED
    call = mock_slack.chat_postMessage.call_args
    text = call.kwargs["text"]
    assert "auto-closed" in text
    assert "1h without activity" in text
    assert "автозакрыт" not in text


def test_reclaim_mirror_reservations_tick_does_not_crash_under_language_wrap(monkeypatch):
    """Regression guard: the `bot_language()` wrapper around the reclaim must
    not break the normal path of re-queueing a stuck reservation."""
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    team = _team()
    req = _request(team)
    stuck_mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="500.1",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id="C_INT",
        text_status=MirrorTextStatus.PENDING,
        files_status=MirrorFilesStatus.PENDING,
        text_attempts=0,
    )
    MirrorEvent.objects.filter(pk=stuck_mev.pk).update(
        created_at=timezone.now() - timedelta(minutes=30)
    )

    with patch("core.services.mirror_pipeline.schedule_deliver_mirror") as mock_schedule:
        reclaim_mirror_reservations_tick()

    mock_schedule.assert_called_once_with(stuck_mev.id)
