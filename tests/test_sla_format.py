"""Tests for SLA formatting for Slack."""

from datetime import UTC, datetime

import pytest
from freezegun import freeze_time

from bolt.blocks.ephemeral import build_request_created
from core.models import Request, RequestUrgency, Team
from core.services.sla_format import (
    build_author_sla_lines,
    build_sla_breach_author_message,
    format_sla_deadline,
)

pytestmark = pytest.mark.django_db


def _team(**kw):
    defaults = dict(trigger="fmt", internal_channel_id="C_FMT", created_by="t", duty_tz="UTC")
    defaults.update(kw)
    return Team.objects.create(**defaults)


def test_format_sla_deadline_none():
    assert format_sla_deadline(None) == "—"


def test_format_sla_deadline_ru_date():
    """The deadline is rendered in Russian, not via the Slack `<!date^>`
    token (which depends on the VIEWER's Slack client language, not the
    bot's text — with an English UI, the date used to show in English).

    Evidence: core/services/sla_format.py format_sla_deadline.
    """
    with freeze_time("2026-06-22 09:00:00"):
        ts = datetime(2026, 6, 25, 15, 30, tzinfo=UTC)
        assert format_sla_deadline(ts) == "25 июня, 15:30"


@pytest.mark.parametrize("month, name", enumerate((
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
), start=1))
def test_all_deadline_months_keep_contextual_translation(month, name):
    from django.utils.translation import override

    deadline = datetime(2026, month, 25, 15, 30, tzinfo=UTC)
    with override("ru"):
        assert format_sla_deadline(deadline, now=datetime(2025, 1, 1, tzinfo=UTC)) == f"25 {name}, 15:30"


def test_format_sla_deadline_today_relative():
    with freeze_time("2026-06-25 09:00:00"):
        ts = datetime(2026, 6, 25, 15, 30, tzinfo=UTC)
        assert format_sla_deadline(ts) == "сегодня, 15:30"


def test_format_sla_deadline_tomorrow_relative():
    with freeze_time("2026-06-25 09:00:00"):
        ts = datetime(2026, 6, 26, 10, 0, tzinfo=UTC)
        assert format_sla_deadline(ts) == "завтра, 10:00"


def test_format_sla_deadline_uses_team_tz():
    # Yekaterinburg is UTC+5: 20:30 UTC on the 25th = 01:30 local on the 26th.
    team = _team(duty_tz="Asia/Yekaterinburg")
    ts = datetime(2026, 6, 25, 20, 30, tzinfo=UTC)
    with freeze_time("2026-06-22 09:00:00"):
        assert format_sla_deadline(ts, team=team) == "26 июня, 01:30"


@pytest.mark.parametrize(
    "urgency, expected_hint",
    [
        (RequestUrgency.NORMAL, "рабочие часы"),
        (RequestUrgency.URGENT, "Срочный запрос — срок считается по рабочим часам"),
    ],
)
def test_build_author_sla_lines_with_deadline(urgency, expected_hint):
    ts = datetime(2026, 6, 25, 12, 0, tzinfo=UTC)
    with freeze_time("2026-06-22 09:00:00"):
        lines = build_author_sla_lines(urgency, ts)
    assert len(lines) == 2
    assert "Ожидаемый срок ответа" in lines[0]
    assert "25 июня, 12:00" in lines[0]
    assert expected_hint in lines[1]


def test_build_author_sla_lines_without_deadline():
    lines = build_author_sla_lines(RequestUrgency.NORMAL, None)
    assert len(lines) == 1
    assert "уточним" in lines[0]


def test_request_created_confirmation_includes_deadline():
    """The posted confirmation includes request identity and the formatted SLA."""
    ts = datetime(2026, 6, 25, 12, 0, tzinfo=UTC)
    with freeze_time("2026-06-22 09:00:00"):
        req = Request(
            id=42, team=_team(trigger="helpdesk"),
            urgency=RequestUrgency.NORMAL, sla_deadline=ts,
        )
        text, blocks = build_request_created(req, prefix="!")
    assert "Запрос #42" in text
    assert "!helpdesk" in text
    assert blocks[0]["text"]["text"] == text
    assert "25 июня, 12:00" in text
    assert "рабочие часы" in text


def test_request_created_confirmation_without_deadline():
    """An unknown deadline remains explicit in the actual posted confirmation."""
    req = Request(
        id=7, team=_team(trigger="team"),
        urgency=RequestUrgency.URGENT, sla_deadline=None,
    )
    text, blocks = build_request_created(req, prefix="!")
    assert "Запрос #7" in text
    assert blocks[0]["text"]["text"] == text
    assert "<!date^" not in text
    assert "уточним" in text


def test_build_sla_breach_author_message():
    text = build_sla_breach_author_message(99)
    assert "#99" in text
    assert "в курсе" in text


def test_build_author_sla_lines_weekend_deadline():
    team = _team()
    # Saturday 12:00 UTC
    ts = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    lines = build_author_sla_lines(RequestUrgency.URGENT, ts, team=team)
    assert any("следующей неделе" in line for line in lines)


def test_build_author_sla_lines_spans_weekend_normal():
    from core.models import BotSettings

    bs = BotSettings.load()
    bs.skip_weekends = True
    bs.save()

    team = _team()
    now = datetime(2026, 4, 24, 17, 0, tzinfo=UTC)  # Friday
    deadline = datetime(2026, 4, 27, 12, 0, tzinfo=UTC)  # Monday
    with freeze_time(now):
        lines = build_author_sla_lines(
            RequestUrgency.NORMAL, deadline, team=team, now=now
        )
    assert any("следующей неделе" in line for line in lines)


def test_build_author_sla_lines_weekday_no_weekend_note():
    team = _team()
    ts = datetime(2026, 4, 22, 12, 0, tzinfo=UTC)  # Wednesday
    lines = build_author_sla_lines(RequestUrgency.NORMAL, ts, team=team)
    assert not any("следующей неделе" in line for line in lines)
