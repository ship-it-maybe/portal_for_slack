"""SLA tests: confirmation to the author and a breach notification."""

from datetime import timedelta
from unittest.mock import ANY, MagicMock, call

import pytest
from django.utils import timezone
from freezegun import freeze_time
from slack_sdk.errors import SlackApiError

from bolt.handlers import create_request
from core.models import Request, RequestStatus, RequestUrgency, Team
from core.services.payload import encode_payload
from core.tasks import sla_tick

pytestmark = pytest.mark.django_db


def _team(**kw):
    defaults = dict(trigger="sla", internal_channel_id="C_INT", created_by="t")
    defaults.update(kw)
    return Team.objects.create(**defaults)


def _payload(team):
    return {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "100.1",
        "invocation_ts": "100.1",
        "author": "U_AUTHOR",
        "tail": "помогите",
    }


def _patch_create_network(monkeypatch):
    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *a, **k: "")

    class _Prof:
        name = "Иван"
        department = "Логистика"

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())


def test_create_confirmation_includes_sla_date(monkeypatch):
    _patch_create_network(monkeypatch)
    team = _team()
    view = {
        "state": {"values": {}},
        "private_metadata": encode_payload(_payload(team)),
    }
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "9.9"}

    create_request.handle_create_submit(MagicMock(), {}, view, client)

    req = Request.objects.get(team=team)
    assert req.sla_deadline is not None

    source_calls = [
        c
        for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    ]
    assert len(source_calls) == 1
    text = source_calls[0].kwargs["text"]
    # The deadline is rendered in Russian by our own formatter, not the
    # Slack `<!date^>` token (which depends on the viewer's Slack client language).
    from core.services.sla_format import format_sla_deadline

    assert format_sla_deadline(req.sla_deadline, team=team) in text
    assert "<!date^" not in text
    assert "рабочие часы" in text


def test_sla_tick_posts_to_source_channel(monkeypatch):
    mock_slack = MagicMock()
    mock_slack.chat_postMessage.return_value = {"ok": True, "ts": "400.1"}
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team = _team()
    # Monday 12:00 UTC — within working hours for the default 10-19 window.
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
            urgency=RequestUrgency.NORMAL,
            sla_deadline=past,
            internal_thread_ts="300.3",
            internal_channel_id="C_INT",
        )

        sla_tick()

    req.refresh_from_db()
    assert req.sla_breach_notified_at is not None

    # Both notices suppress unfurling: the internal one carries the duty
    # officer's profile link, which Slack otherwise expands into a login card
    # (see tests/test_bot_posts_do_not_unfurl.py).
    mock_slack.chat_postMessage.assert_has_calls(
        [
            call(
                channel="C_INT",
                thread_ts="300.3",
                # Urgency is shown as a Russian word, not the raw
                # `req.urgency` code (`normal`).
                text=f":rotating_light: SLA #{req.id} (обычный). команда.",
                metadata=ANY,
                unfurl_links=False,
                unfurl_media=False,
            ),
            call(
                channel="C_SRC",
                thread_ts="200.2",
                text=(
                    f":hourglass_flowing_sand: По запросу #{req.id} команде нужно ещё немного "
                    "времени на ответ — мы уже в курсе и скоро ответим в этом треде."
                ),
                metadata=ANY,
                unfurl_links=False,
                unfurl_media=False,
            ),
        ],
        any_order=False,
    )


def test_sla_tick_internal_ping_shows_duty_name_and_urgent_label(monkeypatch):
    """Review finding (owner, item 14): the internal ping used to render the
    duty person's raw Slack ID and an English urgency code
    ("SLA #27 (normal). U0TESTUSER1."). Now it's a name (profile link) and
    a Russian urgency label.

    Evidence: core/tasks.py (sla_tick), core/services/sla_format.py
    (format_urgency_label).
    """
    mock_slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team = _team()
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
            internal_channel_id="C_INT",
            duty_user_id="U0TESTUSER1",
            duty_user_name="Пётр Дежурный",
        )

        sla_tick()

    internal_call = next(
        c for c in mock_slack.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_INT"
    )
    text = internal_call.kwargs["text"]
    assert f"SLA #{req.id} (срочный)." in text
    # The profile link shows the NAME as the visible label (after "|"), not
    # the bare ID — the raw ID still legitimately lives inside the link's deeplink URL.
    assert "|Пётр Дежурный>" in text
    assert text.endswith("Пётр Дежурный>.")
    assert "normal" not in text and "urgent" not in text


def test_sla_tick_skips_normal_on_weekend(monkeypatch):
    mock_slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team = _team()
    # Saturday 12:00 UTC
    with freeze_time("2026-04-25 12:00:00", tz_offset=0):
        past = timezone.now() - timedelta(hours=1)
        req = Request.objects.create(
            team=team,
            source_channel_id="C_SRC",
            source_root_ts="200.2",
            source_invocation_ts="200.2",
            author_user_id="U1",
            question_text="q",
            status=RequestStatus.OPEN,
            urgency=RequestUrgency.NORMAL,
            sla_deadline=past,
            internal_thread_ts="300.3",
        )

        sla_tick()

    req.refresh_from_db()
    assert req.sla_breach_notified_at is None
    mock_slack.chat_postMessage.assert_not_called()


def test_sla_tick_skips_urgent_on_weekend(monkeypatch):
    mock_slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team = _team()
    with freeze_time("2026-04-25 12:00:00", tz_offset=0):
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

    req.refresh_from_db()
    assert req.sla_breach_notified_at is None
    mock_slack.chat_postMessage.assert_not_called()


def test_sla_tick_records_permanent_declines_without_claiming_success(monkeypatch):
    """Definitive access failures remain visible and require explicit recovery."""
    mock_slack = MagicMock()
    mock_slack.chat_postMessage.side_effect = SlackApiError(
        message="err", response={"error": "channel_not_found"}
    )
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)

    team = _team()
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
            sla_deadline=past,
            internal_thread_ts="300.3",
            internal_channel_id="C_INT",
        )

        sla_tick()
        req.refresh_from_db()
        assert req.sla_breach_notified_at is None
        assert req.sla_notifications.filter(status="failed").count() == 2

        calls_after_first = mock_slack.chat_postMessage.call_count
        sla_tick()

    assert mock_slack.chat_postMessage.call_count == calls_after_first
