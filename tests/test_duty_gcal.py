"""Unit tests for parsing the duty person out of Google Calendar."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from core.services.duty.google_calendar import (
    GoogleCalendarDutyProvider,
    _event_covers_now,
    _extract_id_from_description,
)

pytestmark = pytest.mark.django_db


class TestExtractIdFromDescription:
    def test_first_line_slack_mention(self):
        uid, email = _extract_id_from_description("<@U0TESTUSER1>")
        assert uid == "U0TESTUSER1"
        assert email is None

    def test_first_line_bare_slack_id(self):
        uid, email = _extract_id_from_description("U0TESTUSER1")
        assert uid == "U0TESTUSER1"
        assert email is None

    def test_slack_id_on_second_line(self):
        text = "Иван Иванов\nU0TESTUSER1"
        uid, email = _extract_id_from_description(text)
        assert uid == "U0TESTUSER1"
        assert email is None

    def test_slack_id_after_label(self):
        text = "Дежурный: Sample User\nSlack ID: U0TESTUSER1"
        uid, email = _extract_id_from_description(text)
        assert uid == "U0TESTUSER1"

    def test_first_line_email(self):
        uid, email = _extract_id_from_description("user@example.org")
        assert uid is None
        assert email == "user@example.org"

    def test_name_first_line_id_later(self):
        text = "Test User\n<@U0TESTUSER1>\nextra"
        uid, _ = _extract_id_from_description(text)
        assert uid == "U0TESTUSER1"


class TestEventCoversNow:
    def test_timed_event_active(self):
        now = datetime(2025, 6, 2, 12, 0, tzinfo=UTC)
        event = {
            "start": {"dateTime": "2025-06-02T10:00:00+00:00"},
            "end": {"dateTime": "2025-06-02T18:00:00+00:00"},
        }
        assert _event_covers_now(event, now, "UTC") is True

    def test_timed_event_ended(self):
        now = datetime(2025, 6, 2, 19, 0, tzinfo=UTC)
        event = {
            "start": {"dateTime": "2025-06-02T10:00:00+00:00"},
            "end": {"dateTime": "2025-06-02T18:00:00+00:00"},
        }
        assert _event_covers_now(event, now, "UTC") is False

    def test_all_day_event_today(self):
        now = datetime(2025, 6, 2, 15, 0, tzinfo=UTC)
        event = {
            "start": {"date": "2025-06-02"},
            "end": {"date": "2025-06-03"},
        }
        assert _event_covers_now(event, now, "Europe/Moscow") is True


class TestCredentialsRefreshTimeout:
    """token-refresh must not hang without a timeout on the hot path.

    Evidence: google_calendar.py:156 — `creds.refresh(GoogleRequest())` used
    to be called with no time limit (google-auth-transport's `Request` class
    defaults to waiting `_DEFAULT_TIMEOUT=120`s — far longer than the
    `GCAL_TIMEOUT_SEC` (5s) that bounds the main `events().list()` call just
    below. So a single hung token refresh could hold the duty-resolver
    thread for ~2 minutes.
    """

    def _set_google_env(self, monkeypatch):
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
        monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csecret")
        monkeypatch.setenv("GOOGLE_REFRESH_TOKEN", "rtoken")
        monkeypatch.delenv("GOOGLE_ACCESS_TOKEN", raising=False)

    def test_refresh_uses_configured_timeout(self, monkeypatch):
        """`creds.refresh` must get a request with the same GCAL_TIMEOUT_SEC
        as the main API call (not the transport's unlimited/120s default)."""
        self._set_google_env(monkeypatch)

        from core.models import BotSettings

        bs = BotSettings.load()
        bs.gcal_timeout_sec = 5
        bs.save(update_fields=["gcal_timeout_sec"])

        captured_timeouts: list[int | None] = []

        class _FakeCreds:
            valid = False

            def refresh(self, request):
                # Compatible with google.auth.transport.Request: call with a URL,
                # so it reaches session.request(..., timeout=...).
                request("https://oauth2.googleapis.com/token")

        fake_session = MagicMock()

        def _fake_request(method_or_url, *a, **kw):
            captured_timeouts.append(kw.get("timeout"))
            return MagicMock(status_code=200, json=lambda: {})

        fake_session.request = MagicMock(side_effect=_fake_request)

        import core.services.duty.google_calendar as gcal
        from google.auth.transport.requests import Request as RealGoogleRequest

        monkeypatch.setattr(gcal, "Credentials", lambda **kw: _FakeCreds())
        # Real GoogleRequest, but with a fake session — captures timeout=...
        monkeypatch.setattr(
            gcal, "GoogleRequest", lambda: RealGoogleRequest(session=fake_session)
        )

        provider = GoogleCalendarDutyProvider(MagicMock())
        provider._credentials()

        assert captured_timeouts, "Token refresh should have reached the HTTP client."
        assert captured_timeouts[0] == 5
