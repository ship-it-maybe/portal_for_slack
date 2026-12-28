"""Read on-call assignments from published CSV or a private Google Sheet."""

from __future__ import annotations

import csv
import io
import logging
import re
from collections.abc import Sequence
from datetime import date
from functools import partial
from urllib.parse import urljoin, urlsplit

import google.auth
import google_auth_httplib2
import httplib2
import requests
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils.translation import gettext as _
from google.auth.credentials import Credentials
from google.auth.exceptions import GoogleAuthError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from core.slack_client import slack_client

from core.models import DutyMember, DutyRosterEntry, DutyRosterEntrySource, Team
from core.services.idempotency import conditional_update
from core.services.duty.sync_status import (
    PreparedSync,
    RosterSyncReport as SheetSyncReport,
    access_denied,
    run_sync,
    sheets_auth_mode,
)
from core.services.duty.google_calendar import (
    _EMAIL_REGEX,
    _SLACK_ID_REGEX,
    _SLACK_MENTION_REGEX,
    build_google_oauth_credentials,
    email_to_slack_user,
)
from core.services.settings_resolver import get_gcal_timeout_sec
from core.services.duty.roster_import import CSV_IMPORT_COLUMNS, _role_key, _parse_date

logger = logging.getLogger("support_comms.duty.sheet_sync")

_REQUEST_TIMEOUT = 15
_MAX_BYTES = 1024 * 1024
_MAX_REDIRECTS = 5

_ALLOWED_HOST_SUFFIXES = ("docs.google.com", "googleusercontent.com")

_PRIVATE_SHEET_ID_REGEX = re.compile(r"/spreadsheets/d/(?!e/)([a-zA-Z0-9_-]+)")

_SHEET_VALUES_RANGE = "A:Z"

_SHEETS_API_NETWORK_ERRORS = (HttpError, httplib2.HttpLib2Error, OSError)

SHEET_SYNC_COLUMNS: tuple[str, str, str] = ("Дата", "Роль", "Кто")

_DATE_HEADERS = {"date", SHEET_SYNC_COLUMNS[0].lower()}
_ROLE_HEADERS = {"role", SHEET_SYNC_COLUMNS[1].lower()}
_WHO_HEADERS = {"who", SHEET_SYNC_COLUMNS[2].lower(), "member", "дежурный"}


def expected_columns(kind: str) -> tuple[str, ...]:
    """Return the column names used by the selected import format."""
    if kind == "csv":
        return CSV_IMPORT_COLUMNS
    if kind == "sheet":
        return SHEET_SYNC_COLUMNS
    raise ValueError(f"unknown duty format kind: {kind!r}")


class SheetURLNotAllowed(ValueError):
    """The initial URL or a redirect points outside the allowed hosts."""


class OAuthCredentialsNotConfigured(RuntimeError):
    """The installation has no user credentials for private sheets."""


class SheetAuthConfigurationError(RuntimeError):
    """An explicitly selected Sheets account is unavailable."""


def _host_allowed(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme != "https":
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    return any(host == suffix or host.endswith("." + suffix) for suffix in _ALLOWED_HOST_SUFFIXES)


def validate_sheet_url(url: str) -> None:
    if not _host_allowed(url):
        raise SheetURLNotAllowed(_(
            "Use a Google Sheets HTTPS link from docs.google.com or a published CSV on googleusercontent.com."
        ))


def _fetch_csv_text(url: str) -> str:
    """Check each redirect against the same host policy as the original URL."""
    validate_sheet_url(url)
    current = url
    for _hop in range(_MAX_REDIRECTS + 1):
        resp = requests.get(current, timeout=_REQUEST_TIMEOUT, allow_redirects=False)
        if resp.is_redirect:
            location = resp.headers.get("Location")
            if not location:
                raise requests.RequestException(f"redirect without Location header: {current}")
            next_url = urljoin(current, location)
            validate_sheet_url(next_url)
            current = next_url
            continue
        resp.raise_for_status()
        content = resp.content
        if len(content) > _MAX_BYTES:
            raise ValueError(f"sheet file exceeds the {_MAX_BYTES} bytes limit")
        return content.decode("utf-8-sig", errors="replace")
    raise requests.RequestException("too many redirects while fetching the sheet CSV")


def _extract_private_sheet_id(url: str) -> str | None:
    if not _host_allowed(url):
        return None
    m = _PRIVATE_SHEET_ID_REGEX.search(url)
    return m.group(1) if m else None


def _private_sheet_credentials() -> Credentials:
    """Use one configured identity. A failed read must never switch accounts."""
    mode = sheets_auth_mode()
    if mode == "adc":
        try:
            application, _project = google.auth.default(scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
            return application
        except (GoogleAuthError, OSError, ValueError) as exc:
            raise SheetAuthConfigurationError("Google application credentials unavailable for Sheets.") from exc
    if mode == "oauth":
        creds = build_google_oauth_credentials()
        if creds is None:
            raise OAuthCredentialsNotConfigured(
                "Set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and GOOGLE_REFRESH_TOKEN for private Sheets."
            )
        return creds
    raise SheetAuthConfigurationError("Set GOOGLE_SHEETS_AUTH to oauth or adc.")


def _fetch_values_via_oauth(spreadsheet_id: str) -> list[list[str]]:
    creds = _private_sheet_credentials()
    timeout = get_gcal_timeout_sec()
    authed_http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=timeout))
    service = build("sheets", "v4", http=authed_http, cache_discovery=False)
    resp = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=_SHEET_VALUES_RANGE)
        .execute(num_retries=1)
    )
    return resp.get("values") or []


def _values_to_csv_text(values: list[list[str]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    for row in values:
        writer.writerow([str(cell) for cell in row])
    return buf.getvalue()


def _missing_required_columns_error(header: Sequence[str]) -> str | None:
    mapping = _normalize_headers(header)
    if not {"date", "role", "who"} <= mapping.keys():
        return _("The first row must include the Date, Role and Who columns.")
    return None


def check_sheet_url_live(url: str) -> str | None:
    """Block invalid links and explicit denials. A transient outage should not block unrelated setup."""
    private_sheet_id = _extract_private_sheet_id(url)
    if private_sheet_id:
        try:
            values = _fetch_values_via_oauth(private_sheet_id)
        except OAuthCredentialsNotConfigured:
            return None
        except (SheetAuthConfigurationError, GoogleAuthError):
            return _("Google authentication failed. Ask the administrator to check the Sheets account.")
        except HttpError as exc:
            status = getattr(exc.resp, "status", None)
            if status is not None and 500 <= status < 600:
                return None
            return _("Google could not open this spreadsheet. Check the link and grant the bot read access.")
        except (OSError, httplib2.HttpLib2Error):
            return None

        if not values:
            return _("The spreadsheet is empty. Add column headings and at least one shift.")
        return _missing_required_columns_error([str(cell) for cell in values[0]])

    try:
        text = _fetch_csv_text(url)
    except SheetURLNotAllowed as exc:
        return str(exc)
    except (requests.RequestException, ValueError):
        return None

    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        return _("The spreadsheet is empty. Add column headings and at least one shift.")

    return _missing_required_columns_error(header)


def _normalize_headers(fieldnames: Sequence[str] | None) -> dict[str, str]:
    """Match English and Russian column labels, keeping the first occurrence of each field."""
    mapping: dict[str, str] = {}
    for h in fieldnames or []:
        key = (h or "").strip().lower()
        if key in _DATE_HEADERS and "date" not in mapping:
            mapping["date"] = h
        elif key in _ROLE_HEADERS and "role" not in mapping:
            mapping["role"] = h
        elif key in _WHO_HEADERS and "who" not in mapping:
            mapping["who"] = h
    return mapping


def _canonical_header(name: str | None) -> str | None:
    key = (name or "").strip().lower()
    if key in _DATE_HEADERS:
        return "date"
    if key in _ROLE_HEADERS:
        return "role"
    if key in _WHO_HEADERS:
        return "who"
    return None


def _column_groups(fieldnames: Sequence[str] | None) -> list[dict[str, int]]:
    names = list(fieldnames or [])
    kinds = [_canonical_header(name) for name in names]
    date_positions = [idx for idx, kind in enumerate(kinds) if kind == "date"]
    if not date_positions:
        return []

    groups: list[dict[str, int]] = []
    for pos, start in enumerate(date_positions):
        end = date_positions[pos + 1] if pos + 1 < len(date_positions) else len(names)
        group: dict[str, int] = {"date": start}
        for idx in range(start + 1, end):
            kind = kinds[idx]
            if kind in ("role", "who") and kind not in group:
                group[kind] = idx
        groups.append(group)
    return groups


def _read_rows_expanded(text: str) -> tuple[set[str], list[tuple[int, dict[str, str]]]]:
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        return set(), []

    groups = _column_groups(header)
    available = set.intersection(*(set(group) for group in groups)) if groups else set()
    rows: list[tuple[int, dict[str, str]]] = []
    for line_no, row in enumerate(reader, start=2):
        for group in groups:
            expanded = {
                key: row[idx].strip() if idx < len(row) else ""
                for key, idx in group.items()
            }
            if any(expanded.values()):
                rows.append((line_no, expanded))
    return available, rows


def _read_rows(text: str) -> tuple[dict[str, str], list[tuple[int, dict]]]:
    reader = csv.DictReader(io.StringIO(text))
    mapping = _normalize_headers(reader.fieldnames)
    rows = list(enumerate(reader, start=2))
    return mapping, rows


def _is_blank_row(row: dict, fieldnames: Sequence[str]) -> bool:
    return all(not (row.get(name) or "").strip() for name in fieldnames)


def _resolve_who(
    team: Team, raw: str | None, report: SheetSyncReport, line_no: int, *, email_id: str | None = None,
) -> DutyMember | None:
    raw = (raw or "").strip()
    if not raw:
        report.errors.append(f"{line_no}: empty «Who» cell")
        return None

    slack_uid: str | None = None
    if m := _SLACK_MENTION_REGEX.fullmatch(raw):
        slack_uid = m.group(1)
    elif _SLACK_ID_REGEX.fullmatch(raw):
        slack_uid = raw
    elif _EMAIL_REGEX.fullmatch(raw):
        slack_uid = email_id
        if slack_uid is None:
            report.errors.append(f"{line_no}: email {raw!r} did not resolve to a Slack user")
            return None

    if slack_uid:
        # Another importer may win the race to create this member.
        member, created = DutyMember.objects.get_or_create(
            team=team,
            slack_user_id=slack_uid,
            defaults={"display_name": "", "is_active": True},
        )
        if created:
            report.members_created += 1
            from core.services.log_redact import pseudonymize

            logger.info(
                "sheet_sync: auto-created DutyMember team=%s slack_uid=%s",
                team.trigger, pseudonymize(slack_uid),
            )
        return member

    matches = list(DutyMember.objects.filter(team=team, display_name=raw))
    if not matches:
        report.errors.append(
            f"{line_no}: no such duty officer in the directory ({raw!r}) — add a Slack ID"
        )
        return None
    if len(matches) > 1:
        report.errors.append(
            f"{line_no}: several duty officers named {raw!r} — add a Slack ID to disambiguate"
        )
        return None
    return matches[0]


def _upsert_sheet_entry(
    team: Team, day: date, role: str, member: DutyMember, report: SheetSyncReport
) -> None:
    existing = DutyRosterEntry.objects.filter(team=team, date=day, role=role).first()
    if existing is None:
        entry = DutyRosterEntry(
            team=team, date=day, role=role, member=member,
            source=DutyRosterEntrySource.SHEET,
        )
        try:
            with transaction.atomic():
                entry.full_clean()
                entry.save()
        except (IntegrityError, ValidationError):
            existing = DutyRosterEntry.objects.filter(team=team, date=day, role=role).first()
            if existing is None:
                report.errors.append(
                    f"{team.trigger}: concurrent write race for {day} {role} "
                    "— will retry on next sync"
                )
                return
        else:
            report.created += 1
            return

    if existing.source != DutyRosterEntrySource.SHEET:
        return
    if existing.member_id == member.id:
        return

    claimed = conditional_update(
        DutyRosterEntry.objects.filter(pk=existing.pk, source=DutyRosterEntrySource.SHEET),
        member=member,
    )
    if claimed == 1:
        report.updated += 1


def sync_team_sheet(team: Team, *, allow_empty: bool = False, check_only: bool = False) -> SheetSyncReport:
    """Read all shifts before applying any of them."""
    return run_sync(team, "sheet", check_only, partial(_read_sheet, team, allow_empty))


def _read_sheet(team: Team, allow_empty: bool) -> PreparedSync:
    report = SheetSyncReport(outcome="not_configured")
    url = (team.duty_sheet_url or "").strip()
    if not url:
        return report, None
    report.outcome = "failed"

    private_sheet_id = _extract_private_sheet_id(url)
    if private_sheet_id:
        try:
            values = _fetch_values_via_oauth(private_sheet_id)
        except (OAuthCredentialsNotConfigured, SheetAuthConfigurationError) as exc:
            report.outcome = "credentials_missing"
            logger.warning("sheet_sync: %s (team=%s)", exc, team.trigger)
            report.errors.append(str(exc))
            return report, None
        except GoogleAuthError as exc:
            logger.error("sheet_sync: Google auth failed team=%s error=%s", team.trigger, type(exc).__name__)
            report.errors.append("Google auth failed. Check the Sheets account.")
            return report, None
        except _SHEETS_API_NETWORK_ERRORS as exc:
            report.denied = access_denied(exc)
            logger.warning("sheet_sync: Sheets API fetch failed team=%s error=%s", team.trigger, type(exc).__name__)
            report.errors.append(f"Sheets API fetch failed: {type(exc).__name__}")
            return report, None
        text = _values_to_csv_text(values)
    else:
        try:
            text = _fetch_csv_text(url)
        except SheetURLNotAllowed as exc:
            report.errors.append(str(exc))
            return report, None
        except (requests.RequestException, ValueError) as exc:
            report.denied = access_denied(exc)
            logger.warning("sheet_sync: fetch failed team=%s error=%s", team.trigger, type(exc).__name__)
            report.errors.append(f"fetch failed: {type(exc).__name__}")
            return report, None

    report.outcome = "partial"
    available, rows = _read_rows_expanded(text)
    required_missing = {"date", "role", "who"} - available
    if required_missing:
        report.add_issue(_("Missing column headings: %(headers)s.") % {"headers": ", ".join(sorted(required_missing))})
        return report, None

    slots: dict[tuple[date, str], tuple[int, str, str | None]] = {}
    role_names: dict[str, tuple[str, str]] = {}
    for line_no, row in rows:
        if _is_blank_row(row, ("date", "role", "who")):
            continue
        date_raw = row.get("date", "")
        role_raw = row.get("role", "")
        who_raw = row.get("who", "")

        try:
            day = _parse_date(date_raw)
        except ValueError as exc:
            report.add_issue(f"{line_no}: {exc}")
            continue
        try:
            role = _role_key(role_raw, role_names, str(line_no))
        except ValueError as exc:
            report.add_issue(f"{line_no}: {exc}")
            continue
        if (day, role) in slots:
            report.add_issue(f"{line_no}: " + _("duplicate date and role (%(day)s %(role)s)") % {
                "day": day, "role": role,
            })
            continue

        email_id = email_to_slack_user(slack_client, who_raw) if _EMAIL_REGEX.fullmatch(who_raw) else None
        slots[(day, role)] = line_no, who_raw, email_id
    return report, partial(_apply_sheet, team, report, slots, allow_empty)


def _apply_sheet(
    team: Team, report: SheetSyncReport, slots: dict[tuple[date, str], tuple[int, str, str | None]],
    allow_empty: bool,
) -> None:
    desired: dict[tuple[date, str], DutyMember] = {}
    for (day, role), (line_no, who_raw, email_id) in slots.items():
        member = _resolve_who(team, who_raw, report, line_no, email_id=email_id)
        if member is None:
            report.issues.append(
                f"{line_no}: " + _("Check the duty directory or enter the person's Slack member ID.")
            )
            continue
        if not member.is_active:
            report.add_issue(f"{line_no}: " + _("This duty officer is inactive."))
            continue
        desired[(day, role)] = member

    report.matched = len(desired)
    if not report.errors and not desired and not allow_empty and DutyRosterEntry.objects.filter(
        team=team, source=DutyRosterEntrySource.SHEET,
    ).exists():
        report.add_issue(_(
            "No shifts found. To remove shifts from this source, confirm an empty schedule."
        ))
    if report.errors:
        return
    for (day, role), member in desired.items():
        _upsert_sheet_entry(team, day, role, member, report)

    if report.errors:
        return

    stale = DutyRosterEntry.objects.filter(
        team=team, source=DutyRosterEntrySource.SHEET
    )
    for entry in stale:
        if (entry.date, entry.role) not in desired:
            # A manual assignment made after the initial read must survive cleanup.
            deleted_count, _deleted = DutyRosterEntry.objects.filter(
                pk=entry.pk, source=DutyRosterEntrySource.SHEET
            ).delete()
            report.deleted += deleted_count

    report.outcome = "success"


def sync_all_teams() -> dict[str, SheetSyncReport]:
    reports: dict[str, SheetSyncReport] = {}
    for team in Team.objects.all():
        try:
            reports[team.trigger] = sync_team_sheet(team)
        except Exception as exc:  # noqa: BLE001
            logger.warning("sheet_sync: unexpected error syncing team=%s error=%s", team.trigger, type(exc).__name__)
            reports[team.trigger] = SheetSyncReport(outcome="failed", errors=["Unexpected synchronization failure"])
    return reports
