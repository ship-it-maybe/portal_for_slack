"""Google Sheets synchronization contracts for the duty roster.

The suite covers public CSV and authenticated private-sheet transports, parsing,
assignee resolution, source coexistence, concurrency, validation, scheduled
synchronization, admin scoping, and database retry behavior. Network calls are
mocked at the requests or Google API client boundary.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

import pytest
import requests
from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError as DjangoValidationError
from django.test import Client
from django.urls import reverse
from freezegun import freeze_time

from bolt.handlers import create_request
from core.models import DutyMember, DutyRosterEntry, DutyRosterEntrySource, Team, TeamMembership
from core.models import IntakePath, Request, RequestUrgency, Zone, ZoneOutcomeType
from core.services.duty import sheet_sync
from core.services.duty.sheet_sync import (
    OAuthCredentialsNotConfigured,
    SheetSyncReport,
    SheetURLNotAllowed,
    _normalize_headers,
    check_sheet_url_live,
    sync_all_teams,
    sync_team_sheet,
    validate_sheet_url,
)

pytestmark = pytest.mark.django_db


def test_partial_refresh_keeps_last_success(monkeypatch):
    from django.core.cache import cache
    from core.services.duty.sync_status import sync_status

    cache.clear()
    team = _team(duty_sheet_url=_VALID_URL)
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\n2026-07-20,docs,U12345678\n")
    assert sync_team_sheet(team).outcome == "success"
    complete = sync_status(team, "sheet").last_complete_at
    def failed_read(url):
        raise requests.ConnectionError("secret-url")
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", failed_read)
    assert sync_team_sheet(team).outcome == "failed"
    assert sync_status(team, "sheet").last_complete_at == complete
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\nbroken,docs,U12345678\n")
    assert sync_team_sheet(team).outcome == "partial"
    assert sync_status(team, "sheet").last_complete_at == complete
    assert DutyRosterEntry.objects.filter(team=team).exists()
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\n")
    assert sync_team_sheet(team).outcome == "partial"
    assert DutyRosterEntry.objects.filter(team=team).exists()
    assert sync_team_sheet(team, allow_empty=True).outcome == "success"
    assert not DutyRosterEntry.objects.filter(team=team).exists()


def test_check_only_preserves_assignments_and_members(monkeypatch):
    team = _team(duty_sheet_url=_VALID_URL)
    member = _member(team)
    entry = _entry(team, member, date(2026, 7, 20))
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\n2026-07-20,default,U12345678\n")
    assert sync_team_sheet(team, check_only=True).outcome == "success"
    entry.refresh_from_db()
    assert entry.member_id == member.id
    assert DutyMember.objects.filter(team=team).count() == 1


def test_scheduled_read_publishes_sheet_status(monkeypatch):
    from core import tasks
    from core.services.duty.sync_status import sync_status
    from django.core.cache import cache

    cache.clear()
    team = _team(duty_sheet_url=_VALID_URL)
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: "date,role,who\n")
    tasks.sheet_roster_sync_tick()
    assert sync_status(team, "sheet").outcome == "success"

_VALID_URL = "https://docs.google.com/spreadsheets/d/e/FAKE/pub?output=csv"


def _team(trigger="qa", *, duty_sheet_url="", **kw):
    return Team.objects.create(
        trigger=trigger,
        internal_channel_id=f"C_INT_{trigger}",
        created_by="t",
        duty_sheet_url=duty_sheet_url,
        **kw,
    )


def _member(team, slack_user_id="U_MEMBER", display_name="Мария Дежурная", **kw):
    return DutyMember.objects.create(
        team=team, slack_user_id=slack_user_id, display_name=display_name, **kw
    )


def _entry(team, member, on, role="default", source=DutyRosterEntrySource.SHEET):
    return DutyRosterEntry.objects.create(
        team=team, date=on, role=role, member=member, source=source
    )


class _FakeResponse:
    def __init__(self, content=b"", status_code=200, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.content = content

    @property
    def is_redirect(self):
        return self.status_code in (301, 302, 303, 307, 308) and "Location" in self.headers

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def _install_fake_get(monkeypatch, responses_by_url):
    """responses_by_url: {url: _FakeResponse | Exception | callable() -> ...}"""

    def _fake_get(url, timeout=None, allow_redirects=False):
        resp = responses_by_url.get(url)
        if resp is None:
            raise requests.ConnectionError(f"no fake response configured for {url}")
        if isinstance(resp, Exception):
            raise resp
        if callable(resp):
            resp = resp()
        return resp

    monkeypatch.setattr(sheet_sync.requests, "get", _fake_get)


def _csv_response(text: str) -> _FakeResponse:
    return _FakeResponse(content=text.encode("utf-8"))


_PRIVATE_URL = "https://docs.google.com/spreadsheets/d/16f745hNu1oTESTID/edit#gid=0"


class _FakeSheetsExecutable:
    def __init__(self, payload):
        self._payload = payload

    def execute(self, num_retries=0):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeSheetsValues:
    def __init__(self, payload, captured):
        self._payload = payload
        self._captured = captured

    def get(self, spreadsheetId, range):  # noqa: A002 - matches googleapiclient signature
        self._captured["spreadsheetId"] = spreadsheetId
        self._captured["range"] = range
        return _FakeSheetsExecutable(self._payload)


class _FakeSheetsSpreadsheets:
    def __init__(self, payload, captured):
        self._payload = payload
        self._captured = captured

    def values(self):
        return _FakeSheetsValues(self._payload, self._captured)


class _FakeSheetsService:
    def __init__(self, payload, captured):
        self._payload = payload
        self._captured = captured

    def spreadsheets(self):
        return _FakeSheetsSpreadsheets(self._payload, self._captured)


def _install_fake_sheets_api(monkeypatch, values=None, *, error=None, creds_missing=False):
    """Install fake OAuth credentials and a fake Sheets API service.

    creds_missing makes the credential builder return None without network use.
    """
    captured: dict = {}

    if creds_missing:
        monkeypatch.setattr(sheet_sync, "build_google_oauth_credentials", lambda: None)
    else:
        monkeypatch.setattr(
            sheet_sync, "build_google_oauth_credentials", lambda: object()
        )

    payload = error if error is not None else {"values": values or []}
    monkeypatch.setattr(sheet_sync, "build", lambda *a, **kw: _FakeSheetsService(payload, captured))
    return captured


def test_private_sheet_uses_read_only_application_credentials_for_preview_and_import(monkeypatch):
    from core.services.duty.sync_status import sync_status

    team = _team(duty_sheet_url=_PRIVATE_URL)
    values = [["date", "role", "who"], ["2026-12-28", "desk", "U10000001"]]
    _install_fake_sheets_api(monkeypatch, values)
    monkeypatch.setenv("GOOGLE_SHEETS_AUTH", "adc")
    credentials = object()
    default = MagicMock(return_value=(credentials, "project"))
    monkeypatch.setattr("google.auth.default", default)
    http = MagicMock()
    monkeypatch.setattr(sheet_sync.google_auth_httplib2, "AuthorizedHttp", http)
    oauth = MagicMock(return_value=None)
    monkeypatch.setattr(sheet_sync, "build_google_oauth_credentials", oauth)

    assert check_sheet_url_live(_PRIVATE_URL) is None
    preview = sync_team_sheet(team, check_only=True)
    assert preview.matched == 1 and not preview.errors and not team.duty_members.exists()
    report = sync_team_sheet(team)
    assert report.created == 1 and report.changes == preview.changes
    assert default.call_count == http.call_count == 3
    for call in default.call_args_list:
        assert list(call.kwargs["scopes"]) == ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    assert all(call.args[0] is credentials for call in http.call_args_list)
    oauth.assert_not_called()
    assert sync_status(team, "sheet").last_complete_at
    monkeypatch.delenv("GOOGLE_SHEETS_AUTH")
    assert not sync_status(team, "sheet").last_complete_at


@pytest.mark.parametrize("mode", ["adc", "typo"])
def test_wrong_sheet_credentials_never_switch_identities_or_disclose_details(monkeypatch, caplog, mode):
    from google.auth.exceptions import DefaultCredentialsError

    team = _team(duty_sheet_url=_PRIVATE_URL)
    entry = _entry(team, _member(team, "U10000001"), date(2026, 12, 28))
    monkeypatch.setenv("GOOGLE_SHEETS_AUTH", mode)
    secret = "private-filename.json"
    default = MagicMock(side_effect=DefaultCredentialsError(secret))
    monkeypatch.setattr("google.auth.default", default)
    oauth = MagicMock(return_value=None)
    monkeypatch.setattr(sheet_sync, "build_google_oauth_credentials", oauth)
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", MagicMock(side_effect=AssertionError))
    assert check_sheet_url_live(_PRIVATE_URL)
    report = sync_team_sheet(team)
    assert report.outcome == "credentials_missing" and report.errors
    assert secret not in caplog.text + str(report.errors)
    entry.refresh_from_db()
    oauth.assert_not_called()
    assert default.call_count == (2 if mode == "adc" else 0)


@pytest.mark.parametrize("broken", ["missing", "malformed"])
def test_unreadable_google_credentials_do_not_leak_or_clear_shifts(monkeypatch, tmp_path, broken):
    team = _team(duty_sheet_url=_PRIVATE_URL)
    entry = _entry(team, _member(team, "U10000001"), date(2026, 12, 28))
    path = tmp_path / "private-sheet-identity.json"
    if broken == "malformed":
        path.write_text("invalid credentials", encoding="utf-8")
    monkeypatch.setenv("GOOGLE_SHEETS_AUTH", "adc")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(path))
    monkeypatch.setattr(sheet_sync, "build_google_oauth_credentials", MagicMock(side_effect=AssertionError))
    monkeypatch.setattr(sheet_sync, "build", MagicMock(side_effect=AssertionError))

    message = check_sheet_url_live(_PRIVATE_URL)
    assert message and path.name not in message
    report = sync_team_sheet(team, allow_empty=True)
    assert report.outcome == "credentials_missing" and path.name not in str(report.errors)
    assert entry.pk == DutyRosterEntry.objects.get(team=team).pk


def test_published_sheet_needs_no_google_account(monkeypatch):
    team = _team(duty_sheet_url=_VALID_URL)
    monkeypatch.setenv("GOOGLE_SHEETS_AUTH", "adc")
    monkeypatch.setattr("google.auth.default", MagicMock(side_effect=AssertionError))
    monkeypatch.setattr(sheet_sync, "build_google_oauth_credentials", MagicMock(side_effect=AssertionError))
    csv = "date,role,who\n2026-12-28,desk,U10000001\n"
    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", lambda url: csv)
    assert check_sheet_url_live(_VALID_URL) is None
    assert sync_team_sheet(team).created == 1


def test_manual_edit_during_sheet_fetch_wins_without_partial_import(monkeypatch):
    team = _team(duty_sheet_url=_VALID_URL)
    person = _member(team, "U10000001")

    def read(url):
        _entry(team, person, date(2026, 12, 28), source=DutyRosterEntrySource.MANUAL)
        return "date,role,who\n2026-12-28,default,U10000002\n2026-12-29,desk,U10000003\n"

    monkeypatch.setattr(sheet_sync, "_fetch_csv_text", read)
    report = sync_team_sheet(team)
    assert report.errors and report.outcome == "partial" and not report.changes
    assert DutyRosterEntry.objects.get(team=team).member == person
    assert team.duty_members.count() == 1


class TestPrivateSheetViaOAuth:
    """Read private share links with the same OAuth account used for duty lookup.

    A normal unpublished Sheets URL uses the authenticated Sheets API rather
    than requiring a separate service account or a public export.
    """

    def test_extracts_id_from_normal_share_link(self):
        assert sheet_sync._extract_private_sheet_id(_PRIVATE_URL) == "16f745hNu1oTESTID"

    def test_published_pub_csv_link_is_not_private(self):
        # Published export links remain on the public CSV path for compatibility.
        assert sheet_sync._extract_private_sheet_id(_VALID_URL) is None

    def test_disallowed_host_is_not_private_even_with_matching_path(self):
        assert (
            sheet_sync._extract_private_sheet_id(
                "https://evil.example.com/spreadsheets/d/ABC123/edit"
            )
            is None
        )

    def test_fetch_values_via_oauth_raises_when_credentials_missing(self, monkeypatch):
        """Raise a clear configuration error when OAuth credentials are absent."""
        monkeypatch.setattr(sheet_sync, "build_google_oauth_credentials", lambda: None)
        with pytest.raises(OAuthCredentialsNotConfigured):
            sheet_sync._fetch_values_via_oauth("SPREADSHEET_ID")

    def test_private_url_never_calls_public_csv_fetch(self, monkeypatch):
        """Keep private sheets off the anonymous public-CSV transport."""
        t = _team(duty_sheet_url=_PRIVATE_URL)
        _member(t, slack_user_id="U10000001")
        _install_fake_sheets_api(
            monkeypatch,
            values=[["date", "role", "who"], ["2026-07-11", "default", "U10000001"]],
        )

        def _boom(*a, **k):
            raise AssertionError("приватный путь не должен ходить в requests.get")

        monkeypatch.setattr(sheet_sync.requests, "get", _boom)

        report = sync_team_sheet(t)

        assert report.errors == []
        assert report.created == 1

    def test_values_are_run_through_the_real_parser(self, monkeypatch):
        """Run Sheets API values through the same parser as public CSV data."""
        t = _team(duty_sheet_url=_PRIVATE_URL)
        _member(t, slack_user_id="U10000001", display_name="Аня")
        _install_fake_sheets_api(
            monkeypatch,
            values=[
                ["Дата", "Роль", "Кто"],
                ["2026-07-11", "", "U10000001"],
            ],
        )

        report = sync_team_sheet(t)

        assert report.errors == []
        assert report.created == 1
        entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
        assert entry.member.slack_user_id == "U10000001"
        assert entry.source == DutyRosterEntrySource.SHEET

    def test_missing_oauth_credentials_is_fail_open_clear_error(self, monkeypatch):
        """Report missing OAuth credentials without changing existing entries."""
        t = _team(duty_sheet_url=_PRIVATE_URL)
        member = _member(t, slack_user_id="U10000001")
        existing = _entry(t, member, date(2026, 6, 1))
        _install_fake_sheets_api(monkeypatch, creds_missing=True)

        report = sync_team_sheet(t)

        assert report.created == 0
        assert len(report.errors) == 1
        assert "GOOGLE_CLIENT_ID" in report.errors[0]
        assert DutyRosterEntry.objects.filter(pk=existing.pk).exists()

    def test_missing_credentials_logs_at_warning_not_error(self, monkeypatch, caplog):
        """Log missing OAuth credentials as a configuration warning.

        Temporarily enable propagation so caplog can observe records from the
        application logger.
        """
        import logging

        root = logging.getLogger("support_comms")
        old_propagate = root.propagate
        root.propagate = True

        t = _team(duty_sheet_url=_PRIVATE_URL)
        _install_fake_sheets_api(monkeypatch, creds_missing=True)

        try:
            with caplog.at_level(logging.WARNING, logger="support_comms.duty.sheet_sync"):
                sync_team_sheet(t)
        finally:
            root.propagate = old_propagate

        sheet_sync_records = [
            r for r in caplog.records if r.name == "support_comms.duty.sheet_sync"
        ]
        assert sheet_sync_records
        assert all(r.levelno <= logging.WARNING for r in sheet_sync_records)

    def test_sheets_api_transport_error_is_fail_open(self, monkeypatch):
        t = _team(duty_sheet_url=_PRIVATE_URL)
        member = _member(t, slack_user_id="U10000001")
        existing = _entry(t, member, date(2026, 6, 1))
        _install_fake_sheets_api(monkeypatch, error=TimeoutError("sheets api timed out"))

        report = sync_team_sheet(t)

        assert report.created == 0
        assert len(report.errors) == 1
        assert "Sheets API fetch failed" in report.errors[0]
        assert DutyRosterEntry.objects.filter(pk=existing.pk).exists()

    def test_sheets_api_google_auth_error_is_fail_open(self, monkeypatch):
        from google.auth.exceptions import GoogleAuthError

        t = _team(duty_sheet_url=_PRIVATE_URL)
        _install_fake_sheets_api(monkeypatch, error=GoogleAuthError("token expired"))

        report = sync_team_sheet(t)

        assert report.created == 0
        assert len(report.errors) == 1
        assert "Google auth failed" in report.errors[0]

    def test_fetch_values_via_oauth_builds_authorized_http_with_gcal_timeout(self, monkeypatch):
        """Build an authorized Sheets client with the configured timeout.

        The authorized HTTP transport receives the same timeout used by Google
        Calendar, preventing a synchronous Team validation from hanging on a
        stalled connection.
        """
        from core.services.settings_resolver import get_gcal_timeout_sec

        captured_timeouts: list = []
        real_http_cls = sheet_sync.httplib2.Http

        class _RecordingHttp(real_http_cls):
            def __init__(self, *a, **kw):
                captured_timeouts.append(kw.get("timeout"))
                super().__init__(*a, **kw)

        monkeypatch.setattr(sheet_sync.httplib2, "Http", _RecordingHttp)
        monkeypatch.setattr(sheet_sync, "build_google_oauth_credentials", lambda: object())

        build_calls: list = []

        def _fake_build(*a, **kw):
            build_calls.append(kw)
            return _FakeSheetsService({"values": []}, {})

        monkeypatch.setattr(sheet_sync, "build", _fake_build)

        sheet_sync._fetch_values_via_oauth("SPREADSHEET_ID")

        assert captured_timeouts == [get_gcal_timeout_sec()]
        assert build_calls and build_calls[0].get("http") is not None
        assert "credentials" not in build_calls[0]

    def test_private_url_with_no_duty_sheet_url_change_still_no_network(self, monkeypatch):
        """Treat a blank URL as a no-op regardless of OAuth configuration."""
        t = _team()

        def _boom(*a, **k):
            raise AssertionError("не должно ходить в Sheets API без duty_sheet_url")

        monkeypatch.setattr(sheet_sync, "build", _boom)
        monkeypatch.setattr(sheet_sync, "build_google_oauth_credentials", _boom)

        assert sync_team_sheet(t) == SheetSyncReport(outcome="not_configured")


class TestValidateSheetUrl:
    def test_accepts_docs_google_com(self):
        validate_sheet_url("https://docs.google.com/spreadsheets/d/e/X/pub?output=csv")

    def test_accepts_googleusercontent_subdomain(self):
        validate_sheet_url("https://doc-00-abc-docs.googleusercontent.com/export?id=1")

    def test_rejects_http_scheme(self):
        with pytest.raises(SheetURLNotAllowed):
            validate_sheet_url("http://docs.google.com/spreadsheets/d/e/X/pub?output=csv")

    def test_rejects_unlisted_host(self):
        with pytest.raises(SheetURLNotAllowed):
            validate_sheet_url("https://evil.example.com/csv")

    def test_rejects_host_that_merely_contains_allowed_suffix(self):
        """Reject hosts that merely contain an allowlisted suffix."""
        with pytest.raises(SheetURLNotAllowed):
            validate_sheet_url("https://docs.google.com.evil.com/csv")

    def test_rejects_internal_host(self):
        with pytest.raises(SheetURLNotAllowed):
            validate_sheet_url("https://169.254.169.254/latest/meta-data/")
        with pytest.raises(SheetURLNotAllowed):
            validate_sheet_url("https://localhost/csv")


def test_fetch_follows_redirect_within_whitelist(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001")
    target = "https://doc-00-abc-docs.googleusercontent.com/export?id=1"
    _install_fake_get(monkeypatch, {
        _VALID_URL: _FakeResponse(status_code=302, headers={"Location": target}),
        target: _csv_response("date,role,who\n2026-07-11,default,U10000001\n"),
    })

    report = sync_team_sheet(t)

    assert report.errors == []
    assert report.created == 1


def test_fetch_rejects_redirect_outside_whitelist(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _install_fake_get(monkeypatch, {
        _VALID_URL: _FakeResponse(status_code=302, headers={"Location": "https://evil.example.com/csv"}),
    })

    report = sync_team_sheet(t)

    assert report.created == 0
    assert len(report.errors) == 1
    assert DutyRosterEntry.objects.count() == 0


class TestNormalizeHeaders:
    def test_ru_headers(self):
        assert _normalize_headers(["Дата", "Роль", "Кто"]) == {
            "date": "Дата", "role": "Роль", "who": "Кто",
        }

    def test_en_headers(self):
        assert _normalize_headers(["date", "role", "who"]) == {
            "date": "date", "role": "role", "who": "who",
        }

    def test_case_insensitive(self):
        assert _normalize_headers(["ДАТА", "who"]) == {"date": "ДАТА", "who": "who"}

    def test_role_optional_missing_is_fine(self):
        mapping = _normalize_headers(["Дата", "Кто"])
        assert "role" not in mapping
        assert mapping["date"] == "Дата"


def test_no_url_is_noop_and_never_calls_network(monkeypatch):
    t = _team()

    def _boom(*a, **k):
        raise AssertionError("не должно ходить в сеть без duty_sheet_url")

    monkeypatch.setattr(sheet_sync.requests, "get", _boom)

    assert sync_team_sheet(t) == SheetSyncReport(outcome="not_configured")


def test_creates_entries_from_ru_headers_slack_id(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001", display_name="Аня")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("Дата,Роль,Кто\n2026-07-11,default,U10000001\n"),
    })

    report = sync_team_sheet(t)

    assert report.created == 1
    assert report.errors == []
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member.slack_user_id == "U10000001"
    assert entry.source == DutyRosterEntrySource.SHEET


def test_role_defaults_to_default_when_blank(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,,U10000001\n"),
    })

    report = sync_team_sheet(t)

    assert report.created == 1
    assert DutyRosterEntry.objects.filter(team=t, role="default").exists()


def test_role_column_entirely_missing_is_error(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,who\n2026-07-11,U10000001\n"),
    })

    report = sync_team_sheet(t)

    assert report.errors and report.created == 0
    assert not DutyRosterEntry.objects.filter(team=t).exists()


def test_role_values_are_normalized_to_slug(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,Lead On Duty,U10000001\n"),
    })

    report = sync_team_sheet(t)

    assert report.created == 1
    assert DutyRosterEntry.objects.filter(team=t, role="lead-on-duty").exists()


def test_wide_sheet_row_imports_multiple_role_triplets(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    for slack_id in ("U123ONCL1", "U123LEAD2", "U123SUPP3", "U123LAUN4"):
        _member(t, slack_user_id=slack_id)
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response(
            "date,Role,Who,,,,,,,,,date,Role,Who,,date,Role,Who\n"
            "14.07.2026,oncall,U123ONCL1,,,,,,,,,14.07.2026,supplier,U123SUPP3,,14.07.2026,launch,U123LAUN4\n"
            "15.07.2026,lead,U123LEAD2\n"
        ),
    })

    report = sync_team_sheet(t)

    assert report.errors == []
    assert report.created == 4
    assert DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 14), role="oncall").exists()
    assert DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 14), role="supplier").exists()
    assert DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 14), role="launch").exists()
    assert DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 15), role="lead").exists()


def test_who_mention_format_resolves(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,<@U10000001>\n"),
    })

    report = sync_team_sheet(t)
    assert report.created == 1


def test_who_email_resolves_via_slack_lookup(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U_EMAIL")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,ann@example.com\n"),
    })
    monkeypatch.setattr(sheet_sync, "email_to_slack_user", lambda client, email: "U_EMAIL")

    report = sync_team_sheet(t)

    assert report.created == 1
    entry = DutyRosterEntry.objects.get(team=t)
    assert entry.member.slack_user_id == "U_EMAIL"


def test_who_email_unresolved_is_row_error(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,ghost@example.com\n"),
    })
    monkeypatch.setattr(sheet_sync, "email_to_slack_user", lambda client, email: None)

    report = sync_team_sheet(t)

    assert report.created == 0
    assert len(report.errors) == 1
    assert DutyRosterEntry.objects.count() == 0


def test_who_slack_id_auto_creates_member(monkeypatch):
    """Auto-create a member for a Slack ID, leaving its unknown name blank."""
    t = _team(duty_sheet_url=_VALID_URL)
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,UNEWMEMBER1\n"),
    })

    report = sync_team_sheet(t)

    assert report.created == 1
    assert report.members_created == 1
    member = DutyMember.objects.get(team=t, slack_user_id="UNEWMEMBER1")
    assert member.display_name == ""


def test_who_plain_name_resolves_from_directory(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001", display_name="Аня")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,Аня\n"),
    })

    report = sync_team_sheet(t)

    assert report.created == 1
    assert report.members_created == 0
    entry = DutyRosterEntry.objects.get(team=t)
    assert entry.member.slack_user_id == "U10000001"


def test_who_plain_name_not_in_directory_is_error_no_autocreate(monkeypatch):
    """Reject an unknown plain name because it cannot be addressed in Slack."""
    t = _team(duty_sheet_url=_VALID_URL)
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,Незнакомец\n"),
    })

    report = sync_team_sheet(t)

    assert report.created == 0
    assert DutyMember.objects.count() == 0
    assert len(report.errors) == 1
    assert "Slack ID" in report.errors[0]


def test_who_plain_name_ambiguous_is_error(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U1", display_name="Аня")
    _member(t, slack_user_id="U2", display_name="Аня")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,Аня\n"),
    })

    report = sync_team_sheet(t)

    assert report.created == 0
    assert len(report.errors) == 1
    assert DutyRosterEntry.objects.count() == 0


def test_bad_date_makes_batch_atomic(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response(
            "date,role,who\nnot-a-date,default,U10000001\n2026-07-12,default,U10000001\n"
        ),
    })

    report = sync_team_sheet(t)

    assert report.created == 0
    assert not DutyRosterEntry.objects.filter(team=t).exists()
    assert len(report.errors) == 1


def test_dotted_date_format_is_accepted(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n14.07.2026,lead,U10000001\n"),
    })

    report = sync_team_sheet(t)

    assert report.created == 1
    assert report.errors == []
    assert DutyRosterEntry.objects.filter(
        team=t, date=date(2026, 7, 14), role="lead"
    ).exists()


@pytest.mark.django_db(transaction=True)
def test_sheet_role_and_date_drive_request_duty_resolution(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    member = _member(t, slack_user_id="U123LEAD9", display_name="Пётр Дежурный")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n14.07.2026,lead,U123LEAD9\n"),
    })

    report = sync_team_sheet(t)
    assert report.errors == []

    path = IntakePath.objects.create(team=t, name="Сообщить о проблеме")
    zone = Zone.objects.create(
        team=t,
        name="Операционное управление",
        intake_path=path,
        outcome_type=ZoneOutcomeType.MIRROR,
        duty_role="lead",
    )

    monkeypatch.setattr(
        create_request, "fetch_user_display_name", lambda *a, **k: member.display_name
    )

    class _Prof:
        name = "Автор"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    payload = {
        "channel": "C_SRC",
        "thread_ts": "10.0",
        "invocation_ts": "10.1",
        "author": "U_AUTH",
        "team_id": t.id,
    }
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "500.5"}

    with freeze_time("2026-07-14 08:00:00"):
        create_request._process_create(
            client, t, payload, zone.id, RequestUrgency.NORMAL, "вопрос"
        )

    req = Request.objects.get(team=t)
    assert req.duty_user_id == "U123LEAD9"


def test_blank_rows_are_ignored(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,U10000001\n,,\n , , \n"),
    })

    report = sync_team_sheet(t)

    assert report.created == 1
    assert report.errors == []


def test_missing_required_columns_reports_error(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("foo,bar\n1,2\n"),
    })

    report = sync_team_sheet(t)

    assert len(report.errors) == 1
    assert DutyRosterEntry.objects.count() == 0


def test_file_over_size_cap_is_fail_open_error(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    huge = _FakeResponse(content=b"x" * (sheet_sync._MAX_BYTES + 1))
    _install_fake_get(monkeypatch, {_VALID_URL: huge})

    report = sync_team_sheet(t)

    assert len(report.errors) == 1
    assert DutyRosterEntry.objects.count() == 0


def test_network_error_is_fail_open_does_not_touch_existing(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    m = _member(t, slack_user_id="U10000001")
    _entry(t, m, on=date(2026, 7, 11))
    _install_fake_get(monkeypatch, {_VALID_URL: requests.ConnectionError("boom")})

    report = sync_team_sheet(t)

    assert len(report.errors) == 1
    assert DutyRosterEntry.objects.filter(team=t).count() == 1


def test_http_error_status_is_fail_open(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _install_fake_get(monkeypatch, {_VALID_URL: _FakeResponse(status_code=404)})

    report = sync_team_sheet(t)

    assert len(report.errors) == 1


def test_manual_entry_never_touched_by_sheet_sync(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    manual_member = _member(t, slack_user_id="UMANUALMEM", display_name="Ручной")
    _member(t, slack_user_id="USHEETMEM1", display_name="Из таблицы")
    _entry(t, manual_member, on=date(2026, 7, 11), source=DutyRosterEntrySource.MANUAL)
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,USHEETMEM1\n"),
    })

    report = sync_team_sheet(t)

    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member_id == manual_member.id  # Preserved unchanged.
    assert entry.source == DutyRosterEntrySource.MANUAL
    assert report.created == 0
    assert report.updated == 0


def test_gcal_entry_never_touched_by_sheet_sync(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    gcal_member = _member(t, slack_user_id="UGCALMEMBR", display_name="Из календаря")
    _member(t, slack_user_id="USHEETMEM1", display_name="Из таблицы")
    _entry(t, gcal_member, on=date(2026, 7, 11), source=DutyRosterEntrySource.GCAL)
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,USHEETMEM1\n"),
    })

    sync_team_sheet(t)

    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member_id == gcal_member.id
    assert entry.source == DutyRosterEntrySource.GCAL


def test_upsert_sheet_entry_toctou_race_manual_edit_wins(monkeypatch):
    """Ensure a concurrent manual edit wins over a sheet upsert.

    The upsert reads a sheet-owned row, then a manual edit changes its source
    before the conditional update. Claiming source=SHEET in the update prevents
    synchronization from overwriting the manual assignment.
    """
    from core.services.duty import sheet_sync as sheet_sync_module

    t = _team()
    sheet_member = _member(t, slack_user_id="USHEETMEM1", display_name="Из таблицы")
    new_sheet_member = _member(t, slack_user_id="USHEETMEM2", display_name="Новый из таблицы")
    entry = _entry(t, sheet_member, on=date(2026, 7, 11), source=DutyRosterEntrySource.SHEET)

    real_conditional_update = sheet_sync_module.conditional_update

    def _racy_conditional_update(queryset, **fields):
        # Apply a manual edit after the source was read but before the
        # conditional update claims the row.
        DutyRosterEntry.objects.filter(pk=entry.pk).update(
            source=DutyRosterEntrySource.MANUAL
        )
        return real_conditional_update(queryset, **fields)

    monkeypatch.setattr(sheet_sync_module, "conditional_update", _racy_conditional_update)

    report = SheetSyncReport()
    sheet_sync_module._upsert_sheet_entry(
        t, date(2026, 7, 11), "default", new_sheet_member, report
    )

    entry.refresh_from_db()
    assert entry.source == DutyRosterEntrySource.MANUAL
    assert entry.member_id == sheet_member.id  # Synchronization preserves the manual edit.
    assert report.updated == 0


def test_updates_existing_sheet_entry(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    old = _member(t, slack_user_id="UOLDMEMBER")
    new = _member(t, slack_user_id="UNEWMEMBER")
    _entry(t, old, on=date(2026, 7, 11), source=DutyRosterEntrySource.SHEET)
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,UNEWMEMBER\n"),
    })

    report = sync_team_sheet(t)

    assert report.created == 0
    assert report.updated == 1
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member_id == new.id


@pytest.mark.parametrize("bad_row", ["invalid,editor,U10000001", "2026-07-11,editor,"])
def test_invalid_row_keeps_previous_shifts_until_complete_refresh(monkeypatch, bad_row):
    team = _team(duty_sheet_url=_VALID_URL)
    member = _member(team, slack_user_id="U10000001")
    previous = _entry(team, member, on=date(2026, 7, 11), role="editor")
    csv = "date,role,who\n2026-07-12,help,U10000001\n"
    _install_fake_get(monkeypatch, {_VALID_URL: _csv_response(csv + bad_row + "\n")})
    partial = sync_team_sheet(team)
    assert partial.errors and partial.created == 0
    assert partial.deleted == 0
    assert DutyRosterEntry.objects.filter(pk=previous.pk, member=member).exists()

    _install_fake_get(monkeypatch, {_VALID_URL: _csv_response(csv)})
    complete = sync_team_sheet(team)
    assert not complete.errors and complete.deleted == 1
    assert not DutyRosterEntry.objects.filter(pk=previous.pk).exists()


def test_stale_sheet_entry_removed_when_missing_from_new_file(monkeypatch):
    """Replace the complete prior set of sheet-sourced entries."""
    t = _team(duty_sheet_url=_VALID_URL)
    m = _member(t, slack_user_id="U10000001")
    _entry(t, m, on=date(2026, 7, 11), source=DutyRosterEntrySource.SHEET)
    _entry(t, m, on=date(2099, 1, 1), source=DutyRosterEntrySource.SHEET)  # Also replaced.
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-12,default,U10000001\n"),
    })

    report = sync_team_sheet(t)

    assert report.deleted == 2
    assert report.created == 1
    remaining = list(DutyRosterEntry.objects.filter(team=t).values_list("date", flat=True))
    assert remaining == [date(2026, 7, 12)]


def test_stale_delete_toctou_manual_edit_survives_concurrent_sync(monkeypatch):
    """Preserve a stale candidate that becomes manual before deletion.

    Stale-delete in `sync_team_sheet` used to remove rows with a bare
    `entry.delete()` (DELETE WHERE id=pk) WITHOUT checking `source` in the
    DELETE itself — unlike the update path above
    (`test_upsert_sheet_entry_toctou_race_manual_edit_wins`), which was
    already claim-then-act. The race: between the SELECT of the stale set
    (source=sheet) and the DELETE, a concurrent manual edit
    (`duty_page_assign_cell_view`) flips the same row to source=manual — a
    bare DELETE would silently remove it. The fix is a conditional DELETE
    with `source=SHEET` in the WHERE clause, symmetric to the claim above;
    rowcount=0 on a row that is no longer sheet-owned.

    A sheet row can be selected as stale and then changed manually before the
    delete. The conditional delete must include source=SHEET so it does not
    remove a row that no longer belongs to synchronization.
    """
    t = _team(duty_sheet_url=_VALID_URL)
    sheet_member = _member(t, slack_user_id="USHEETMEM1", display_name="Из таблицы")
    manual_member = _member(t, slack_user_id="UMANUALMEM", display_name="Ручной")
    victim = _entry(t, sheet_member, on=date(2026, 7, 12), source=DutyRosterEntrySource.SHEET)
    # The missing date makes this row a candidate for stale deletion.
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,USHEETMEM1\n"),
    })

    real_filter = DutyRosterEntry.objects.filter

    def _racing_filter(*a, **kw):
        # Intercept the conditional stale-row delete, not the initial selection.
        # Commit a manual edit between selection and deletion, matching a valid
        # READ COMMITTED interleaving.
        if kw.get("pk") == victim.pk and kw.get("source") == DutyRosterEntrySource.SHEET:
            DutyRosterEntry.objects.filter(pk=victim.pk).update(
                source=DutyRosterEntrySource.MANUAL, member=manual_member
            )
        return real_filter(*a, **kw)

    monkeypatch.setattr(DutyRosterEntry.objects, "filter", _racing_filter)

    report = sync_team_sheet(t)

    survivor = DutyRosterEntry.objects.filter(
        team=t, date=date(2026, 7, 12), role="default"
    ).first()
    assert survivor is not None, (
        f"Cleanup removed a shift changed to manual during the transaction ({report})"
    )
    assert survivor.source == DutyRosterEntrySource.MANUAL
    assert survivor.member_id == manual_member.id
    assert report.deleted == 0  # The conditional delete did not own the row.


@pytest.mark.django_db(transaction=True)
def test_resolve_who_member_autocreate_race_returns_concurrent_member():
    """Return the member inserted by a concurrent synchronization.

    Between "not found" and `.create()` in `_resolve_who`, a concurrent
    sync could insert (team, slack_uid) first — a bare `.create()` would
    hit `uniq_duty_member_team_slack_user_id` with an IntegrityError and
    fail the ENTIRE sync run (not just one row). The fix is `get_or_create`,
    which re-reads on its own after losing the insert race.

    A competing worker may create the same team and Slack-user pair after the
    initial lookup. get_or_create must recover from the unique-constraint race
    by reading the committed row instead of aborting the whole synchronization.

    A separate thread and database connection provide a real committed
    concurrent insert before this worker attempts the same insert.
    """
    import threading
    import unittest.mock as mock

    from core.services.duty.sheet_sync import SheetSyncReport, _resolve_who

    t = _team(trigger="qa-race")
    real_save = DutyMember.save
    call_state = {"n": 0}
    concurrent_member: dict = {}

    def _racing_save(self, *a, **kw):
        if (
            call_state["n"] == 0
            and getattr(self, "slack_user_id", None) == "URACEUSER1"
            and self.team_id == t.id
        ):
            call_state["n"] += 1

            def _concurrent_insert():
                from django.db import connections

                try:
                    concurrent_member["obj"] = DutyMember.objects.create(
                        team=t,
                        slack_user_id="URACEUSER1",
                        display_name="Конкурент",
                        is_active=True,
                    )
                finally:
                    connections.close_all()

            th = threading.Thread(target=_concurrent_insert)
            th.start()
            th.join()
        return real_save(self, *a, **kw)

    report = SheetSyncReport()
    with mock.patch.object(DutyMember, "save", _racing_save):
        member = _resolve_who(t, "URACEUSER1", report, line_no=2)  # Must not raise.

    assert member is not None
    assert member.id == concurrent_member["obj"].id
    assert DutyMember.objects.filter(team=t, slack_user_id="URACEUSER1").count() == 1
    assert report.members_created == 0  # The concurrent worker owns the row.
    assert report.errors == []


def test_idempotent_resync_reports_no_changes(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,U10000001\n"),
    })

    sync_team_sheet(t)
    report2 = sync_team_sheet(t)

    assert report2.created == 0
    assert report2.updated == 0
    assert report2.deleted == 0
    assert report2.errors == []


def test_sync_all_teams_isolates_per_team_errors(monkeypatch):
    ok = _team("ok", duty_sheet_url=_VALID_URL)
    _member(ok, slack_user_id="U10000001")
    bad_url = "https://docs.google.com/spreadsheets/d/e/BAD/pub?output=csv"
    _team("bad", duty_sheet_url=bad_url)
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,U10000001\n"),
        bad_url: requests.ConnectionError("down"),
    })

    reports = sync_all_teams()

    assert reports["ok"].created == 1
    assert reports["ok"].errors == []
    assert len(reports["bad"].errors) == 1


class TestCheckSheetUrlLive:
    def test_bad_host_returns_error_without_network(self, monkeypatch):
        def _boom(*a, **k):
            raise AssertionError("не должно ходить в сеть — host невалиден раньше")

        monkeypatch.setattr(sheet_sync.requests, "get", _boom)
        err = check_sheet_url_live("https://evil.example.com/csv")
        assert err is not None

    def test_valid_header_returns_none(self, monkeypatch):
        _install_fake_get(monkeypatch, {
            _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,U1\n"),
        })
        assert check_sheet_url_live(_VALID_URL) is None

    def test_unrecognized_header_returns_error(self, monkeypatch):
        _install_fake_get(monkeypatch, {_VALID_URL: _csv_response("foo,bar\n1,2\n")})
        assert check_sheet_url_live(_VALID_URL) is not None

    def test_network_error_is_best_effort_none(self, monkeypatch):
        """Do not block saving when the network is temporarily unavailable."""
        _install_fake_get(monkeypatch, {_VALID_URL: requests.ConnectionError("down")})
        assert check_sheet_url_live(_VALID_URL) is None

    def test_empty_file_returns_error(self, monkeypatch):
        _install_fake_get(monkeypatch, {_VALID_URL: _csv_response("")})
        assert check_sheet_url_live(_VALID_URL) is not None


class TestCheckSheetUrlLivePrivate:
    """Validate private sheet links through the authenticated Sheets API.

    Anonymous fetches can turn access failures into ambiguous network results;
    authenticated validation confirms that the configured account can read the
    sheet.
    """

    def test_valid_access_returns_none(self, monkeypatch):
        _install_fake_sheets_api(
            monkeypatch,
            values=[["date", "role", "who"], ["2026-07-11", "default", "U1"]],
        )
        assert check_sheet_url_live(_PRIVATE_URL) is None

    def test_never_hits_anonymous_csv_fetch(self, monkeypatch):
        """Never send a private sheet URL through anonymous requests.get."""
        _install_fake_sheets_api(monkeypatch, values=[["date", "role", "who"], ["2026-07-11", "", "U1"]])

        def _boom(*a, **k):
            raise AssertionError("приватная ссылка не должна ходить в requests.get")

        monkeypatch.setattr(sheet_sync.requests, "get", _boom)
        assert check_sheet_url_live(_PRIVATE_URL) is None

    def test_google_auth_error_returns_error_not_silent_ok(self, monkeypatch):
        from google.auth.exceptions import GoogleAuthError

        _install_fake_sheets_api(monkeypatch, error=GoogleAuthError("token expired"))
        from django.utils.translation import override

        with override("en"):
            assert "Google authentication failed" in check_sheet_url_live(_PRIVATE_URL)
        with override("ru"):
            assert "Не удалось войти в Google" in check_sheet_url_live(_PRIVATE_URL)

    def test_http_403_access_denied_returns_error_not_silent_ok(self, monkeypatch):
        """Return an explicit error when the private sheet denies access."""
        from googleapiclient.errors import HttpError

        resp = MagicMock(status=403)
        _install_fake_sheets_api(
            monkeypatch, error=HttpError(resp, b'{"error": "access denied"}')
        )
        assert check_sheet_url_live(_PRIVATE_URL) is not None

    def test_transient_transport_error_is_best_effort_none(self, monkeypatch):
        """Do not block saving on a transient transport failure."""
        _install_fake_sheets_api(monkeypatch, error=TimeoutError("timed out"))
        assert check_sheet_url_live(_PRIVATE_URL) is None

    def test_http_5xx_is_transient_best_effort_none(self, monkeypatch):
        """Treat Sheets API 5xx responses as transient failures.

        Server failures degrade to a best-effort result, while a 4xx access
        denial remains a blocking validation error.
        """
        from googleapiclient.errors import HttpError

        resp = MagicMock(status=503)
        _install_fake_sheets_api(
            monkeypatch, error=HttpError(resp, b'{"error": "backend error"}')
        )
        assert check_sheet_url_live(_PRIVATE_URL) is None

    def test_http_500_is_transient_best_effort_none(self, monkeypatch):
        """Treat HTTP 500 as a transient server failure."""
        from googleapiclient.errors import HttpError

        resp = MagicMock(status=500)
        _install_fake_sheets_api(
            monkeypatch, error=HttpError(resp, b'{"error": "internal error"}')
        )
        assert check_sheet_url_live(_PRIVATE_URL) is None

    def test_missing_oauth_credentials_is_best_effort_none(self, monkeypatch):
        """Do not block saving when OAuth credentials are unavailable.

        Returning None means the live check could not run, not that access was
        confirmed.
        """
        _install_fake_sheets_api(monkeypatch, creds_missing=True)
        assert check_sheet_url_live(_PRIVATE_URL) is None

    def test_unrecognized_header_returns_error(self, monkeypatch):
        _install_fake_sheets_api(monkeypatch, values=[["foo", "bar"], ["1", "2"]])
        assert check_sheet_url_live(_PRIVATE_URL) is not None

    def test_empty_sheet_returns_error(self, monkeypatch):
        _install_fake_sheets_api(monkeypatch, values=[])
        assert check_sheet_url_live(_PRIVATE_URL) is not None


class TestTeamDutySheetUrlValidation:
    def test_blank_is_allowed_no_network(self, monkeypatch):
        def _boom(*a, **k):
            raise AssertionError("пустой URL не должен ходить в сеть")

        monkeypatch.setattr(sheet_sync.requests, "get", _boom)
        t = Team(trigger="qa", internal_channel_id="C1", created_by="t")
        t.full_clean()  # A blank URL is valid.

    def test_rejects_non_whitelisted_host(self, monkeypatch):
        t = Team(
            trigger="qa", internal_channel_id="C1", created_by="t",
            duty_sheet_url="https://evil.example.com/csv",
        )
        with pytest.raises(DjangoValidationError):
            t.full_clean()

    def test_accepts_valid_host_when_live_check_passes(self, monkeypatch):
        _install_fake_get(monkeypatch, {
            _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,U1\n"),
        })
        t = Team(
            trigger="qa", internal_channel_id="C1", created_by="t",
            duty_sheet_url=_VALID_URL,
        )
        t.full_clean()  # The valid live response permits saving.

    def test_live_check_skipped_when_url_unchanged_on_resave(self, monkeypatch):
        """Run the live check only when the sheet URL changes.

        Model forms call full_clean before saving; an explicit full_clean here
        reproduces that admin behavior without checking the network on every
        unrelated Team update.
        """
        calls = {"n": 0}

        def _fake_get(url, timeout=None, allow_redirects=False):
            calls["n"] += 1
            return _csv_response("date,role,who\n2026-07-11,default,U10000001\n")

        monkeypatch.setattr(sheet_sync.requests, "get", _fake_get)
        t = Team(trigger="qa", internal_channel_id="C1", created_by="t", duty_sheet_url=_VALID_URL)
        t.full_clean()
        t.save()
        assert calls["n"] == 1

        t.duty_tz = "Europe/Moscow"  # Leave duty_sheet_url unchanged.
        t.full_clean()
        assert calls["n"] == 1, "Reusing the same URL should avoid a second fetch."

    def test_live_check_reruns_when_url_changes(self, monkeypatch):
        other_url = "https://docs.google.com/spreadsheets/d/e/OTHER/pub?output=csv"
        _install_fake_get(monkeypatch, {
            _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,U10000001\n"),
            other_url: _csv_response("date,role,who\n2026-07-11,default,U10000001\n"),
        })
        t = Team(trigger="qa", internal_channel_id="C1", created_by="t", duty_sheet_url=_VALID_URL)
        t.full_clean()
        t.save()

        t.duty_sheet_url = other_url
        t.full_clean()  # The second URL is also valid.


def test_sheet_roster_sync_registered_in_beat_schedule():
    from core.celery import application

    entry = application.conf.beat_schedule["sheet_roster_sync"]
    assert entry["task"] == "core.tasks.sheet_roster_sync_tick"
    assert entry["options"]["expires"] > 0


def test_sheet_roster_sync_tick_calls_sync_all_teams(monkeypatch):
    from core import tasks

    called = {}

    def _fake_sync_all_teams():
        called["ran"] = True
        return {}

    monkeypatch.setattr(sheet_sync, "sync_all_teams", _fake_sync_all_teams)
    tasks.sheet_roster_sync_tick()
    assert called.get("ran") is True


def test_duty_roster_sheet_sync_view_requires_login():
    c = Client()
    resp = c.get(reverse("admin:duty_roster_sheet_sync"))
    assert resp.status_code in (302, 403)


def test_duty_roster_sheet_sync_view_get_200():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:duty_roster_sheet_sync"))
    assert resp.status_code == 200


def test_duty_roster_sheet_sync_view_post_without_url_shows_error():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team()  # No duty_sheet_url is configured.
    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:duty_roster_sheet_sync"), {"team": t.id})
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Duty (Google Sheets)" in body or "settings" in body.lower()


def test_duty_roster_sheet_sync_view_post_runs_sync_and_shows_report(monkeypatch):
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="U10000001", display_name="Аня")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("date,role,who\n2026-07-11,default,U10000001\n"),
    })

    c = Client()
    c.force_login(su)
    resp = c.post(reverse("admin:duty_roster_sheet_sync"), {"team": t.id})

    assert resp.status_code == 200
    assert DutyRosterEntry.objects.filter(team=t, date=date(2026, 7, 11)).exists()
    body = resp.content.decode("utf-8")
    assert "Создано: 1" in body


def test_duty_roster_sheet_sync_view_team_field_scoped_for_lead():
    """Filter the team field to the teams visible to the current lead.

    Permissions are granted separately so the test isolates row-level scoping.
    """
    u = User.objects.create_user("lead", password="x", is_staff=True)
    u.user_permissions.set(Permission.objects.all())
    t1 = _team("a")
    _team("b")  # A lead must not see another team in the form scope.
    TeamMembership.objects.create(user=u, team=t1)

    c = Client()
    c.force_login(u)
    resp = c.get(reverse("admin:duty_roster_sheet_sync"))
    assert resp.status_code == 200
    form = resp.context["form"]
    team_ids = set(form.fields["team"].queryset.values_list("id", flat=True))
    assert team_ids == {t1.id}


def test_duty_roster_sheet_sync_link_present_on_changelist():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_dutyrosterentry_changelist"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert reverse("admin:duty_roster_sheet_sync") in body


def test_empty_roster_changelist_shows_three_ways_hint():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:core_dutyrosterentry_changelist"))
    body = resp.content.decode("utf-8")
    assert reverse("admin:duty_roster_import") in body
    assert reverse("admin:duty_roster_gcal_sync") in body
    assert reverse("admin:duty_roster_sheet_sync") in body


def test_acceptance_journey_3_edit_only_in_sheet_survives_manual(monkeypatch):
    t = _team(duty_sheet_url=_VALID_URL)
    manual_member = _member(t, slack_user_id="UMANUALMEM", display_name="Ручной дежурный")
    alice = _member(t, slack_user_id="UALICEMEM1", display_name="Алиса")
    bob = _member(t, slack_user_id="UBOBMEMBER", display_name="Боб")
    # The operator creates a manual entry for another day.
    _entry(t, manual_member, on=date(2026, 7, 20), source=DutyRosterEntrySource.MANUAL)

    # The first published version assigns Alice on July 11.
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("Дата,Роль,Кто\n2026-07-11,default,UALICEMEM1\n"),
    })
    report1 = sync_team_sheet(t)
    assert report1.created == 1
    assert report1.errors == []
    entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 11), role="default")
    assert entry.member_id == alice.id
    assert entry.source == DutyRosterEntrySource.SHEET

    # The team owner changes the July 11 cell from Alice to Bob in Sheets.
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("Дата,Роль,Кто\n2026-07-11,default,UBOBMEMBER\n"),
    })
    report2 = sync_team_sheet(t)
    assert report2.updated == 1
    assert report2.created == 0
    entry.refresh_from_db()
    assert entry.member_id == bob.id  # The schedule reflects the sheet.

    # The manual entry survives both synchronizations unchanged.
    manual_entry = DutyRosterEntry.objects.get(team=t, date=date(2026, 7, 20))
    assert manual_entry.member_id == manual_member.id
    assert manual_entry.source == DutyRosterEntrySource.MANUAL


def _patch_fake_connection(monkeypatch):
    import core.db_resilience as db_resilience
    from unittest import mock

    fake_conn = mock.Mock()
    monkeypatch.setattr(db_resilience, "connection", fake_conn)
    return fake_conn


def test_sync_team_sheet_retries_whole_transaction_on_db_blip(monkeypatch):
    """Retry the entire transaction when an upsert hits a database blip.

    The partial first attempt rolls back, the final database contains exactly
    two rows, and report counters are not duplicated.
    """
    from django.db import OperationalError

    fake_conn = _patch_fake_connection(monkeypatch)
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="UALICEMEM1", display_name="Алиса")
    _member(t, slack_user_id="UBOBMEMBER", display_name="Боб")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response(
            "Дата,Роль,Кто\n"
            "2026-07-11,default,UALICEMEM1\n"
            "2026-07-12,default,UBOBMEMBER\n"
        ),
    })

    calls = {"n": 0}
    real_filter = DutyRosterEntry.objects.filter

    def flaky_filter(*args, **kwargs):
        calls["n"] += 1
        # The first row is written, the second call fails, and the retry starts
        # clean because the first transaction was rolled back in full.
        if calls["n"] == 2:
            raise OperationalError("SSL SYSCALL error: EOF detected")
        return real_filter(*args, **kwargs)

    monkeypatch.setattr(DutyRosterEntry.objects, "filter", flaky_filter)

    report = sync_team_sheet(t)

    assert report.created == 2
    assert report.updated == 0
    assert report.errors == []
    assert DutyRosterEntry.objects.filter(team=t, source=DutyRosterEntrySource.SHEET).count() == 2
    assert fake_conn.close.call_count == 1


def test_sync_team_sheet_raises_after_sustained_db_blip(monkeypatch):
    from django.db import OperationalError

    fake_conn = _patch_fake_connection(monkeypatch)
    t = _team(duty_sheet_url=_VALID_URL)
    _member(t, slack_user_id="UALICEMEM1", display_name="Алиса")
    _install_fake_get(monkeypatch, {
        _VALID_URL: _csv_response("Дата,Роль,Кто\n2026-07-11,default,UALICEMEM1\n"),
    })
    monkeypatch.setattr(
        DutyRosterEntry.objects,
        "filter",
        MagicMock(side_effect=OperationalError("server closed the connection unexpectedly")),
    )

    with pytest.raises(OperationalError):
        sync_team_sheet(t)

    assert fake_conn.close.call_count == 3  # DEFAULT_ATTEMPTS
    # The manager is mocked, so inspect database state through all().
    assert DutyRosterEntry.objects.all().count() == 0


def test_sheet_validation_hides_remote_details(monkeypatch):
    from google.auth.exceptions import GoogleAuthError
    from googleapiclient.errors import HttpError

    marker = "PRIVATE_API_MESSAGE"
    for error in (GoogleAuthError(marker), HttpError(MagicMock(status=403), marker.encode())):
        _install_fake_sheets_api(monkeypatch, error=error)
        message = check_sheet_url_live(_PRIVATE_URL)
        assert message and marker not in message
    _install_fake_get(monkeypatch, {_VALID_URL: _csv_response(f"{marker},bar\n1,2\n")})
    message = check_sheet_url_live(_VALID_URL)
    assert message and marker not in message
