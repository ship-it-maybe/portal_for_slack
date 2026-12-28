"""Calendar assignment by role. An explicit role line overrides the event title.

Import and live fallback use the same role and contact syntax. Only the live
lookup supports legacy contacts from attendees or the event organizer.
"""

from __future__ import annotations

import functools
import logging
import os
import re
from datetime import UTC, date, datetime, time, timedelta
from html import unescape
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

import socket

import google_auth_httplib2
import httplib2
from django.utils import timezone
from django.utils.translation import gettext as translate
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from core.models import Team
from core.services.duty.base import DutyProvider
from core.services.duty.roster_import import _role_key
from core.services.settings_resolver import get_gcal_timeout_sec

logger = logging.getLogger("support_comms.duty.gcal")

_GCAL_NETWORK_ERRORS = (
    HttpError,
    httplib2.HttpLib2Error,
    socket.timeout,
    socket.gaierror,
    ConnectionError,
    TimeoutError,
    OSError,
)


SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]

_SLACK_MENTION_REGEX = re.compile(r"<@([UW][A-Z0-9]{7,})>")
_SLACK_ID_REGEX = re.compile(r"\b([UW][A-Z0-9]{7,})\b")
_EMAIL_REGEX = re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+")


def _first_non_empty_line(description: str) -> str:
    for line in description.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _extract_id_from_description(description: str | None) -> tuple[str | None, str | None]:
    """Read a Slack ID or email from the first nonempty event description line."""
    if not description:
        return None, None

    head = _first_non_empty_line(description)
    if head:
        if m := _SLACK_MENTION_REGEX.search(head):
            return m.group(1), None
        if "@" in head and not head.startswith("<@"):
            if m := _EMAIL_REGEX.search(head):
                return None, m.group(0)
        if m := _SLACK_ID_REGEX.search(head):
            return m.group(1), None

    if m := _SLACK_MENTION_REGEX.search(description):
        return m.group(1), None
    if m := _SLACK_ID_REGEX.search(description):
        return m.group(1), None
    if m := _EMAIL_REGEX.search(description):
        return None, m.group(0)
    return None, None


_ROLE_LINE = re.compile(r"^[ \t]*(?:role|роль)[ \t]*:(.*)$", re.IGNORECASE | re.MULTILINE)


class CalendarAssignment(NamedTuple):
    role: str
    description: str
    explicit_role: bool


def _event_assignment(
    event: dict, seen: dict[str, tuple[str, str]], location: str, *, shared_role: str = "",
) -> CalendarAssignment:
    """Keep the role directive out of the contact and display name."""
    description = event.get("description") or ""
    # Calendar's rich-text editor can serialize a line break as either a block or a <br>.
    plain = re.sub(r"(?i)</?(?:div|p|li|br)\b[^>]*>", "\n", description)
    plain = unescape(re.sub(r"</?[a-zA-Z][^>]*>", "", plain)).replace("\xa0", " ")
    markers = _ROLE_LINE.findall(plain)
    if not markers:
        if shared_role:
            return CalendarAssignment(shared_role, description, True)
        try:
            role = _role_key(event.get("summary"), seen, location)
        except ValueError as exc:
            hint = translate(
                "For custom titles, set “Shared role” on the calendar or add "
                "a line such as role: default to each description."
            )
            raise ValueError(f"{exc} {hint}") from exc
        return CalendarAssignment(role, description, False)
    key = markers[0].strip()
    if len(markers) != 1 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", key):
        raise ValueError(translate("Use one role line, for example role: default. Copy the key from request routing."))
    if shared_role and key != shared_role:
        raise ValueError(translate(
            "The event role conflicts with the shared role. Remove the role line or fix the calendar."
        ))
    return CalendarAssignment(key, _ROLE_LINE.sub("", plain).strip(), True)


def _event_interval(event: dict, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """UTC instants, including local midnight boundaries on 23- and 25-hour days."""
    start, end = event.get("start") or {}, event.get("end") or {}
    if start.get("date") and end.get("date"):
        first = datetime.combine(date.fromisoformat(start["date"]), time.min, tz)
        last = datetime.combine(date.fromisoformat(end["date"]), time.min, tz)
    else:
        first = datetime.fromisoformat(start.get("dateTime") or "")
        last = datetime.fromisoformat(end.get("dateTime") or "")
        if first.tzinfo is None or last.tzinfo is None:
            raise ValueError("Missing calendar time offset")
    first, last = first.astimezone(UTC), last.astimezone(UTC)
    if first >= last:
        raise ValueError("Invalid calendar interval")
    return first, last


def _event_covers_now(event: dict, now: datetime, team_tz: str) -> bool:
    try:
        tz = ZoneInfo(team_tz or "UTC")
    except (KeyError, ValueError):
        tz = ZoneInfo("UTC")
    first, last = _event_interval(event, tz)
    return first <= now < last


def build_google_oauth_credentials(scopes: list[str] | None = None) -> Credentials | None:
    """Share the user's OAuth grant between Calendar and private Sheets."""
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    refresh_token = os.getenv("GOOGLE_REFRESH_TOKEN")
    access_token = os.getenv("GOOGLE_ACCESS_TOKEN") or None
    if not (client_id and client_secret and refresh_token):
        return None
    creds = Credentials(
        token=access_token,
        refresh_token=refresh_token,
        client_id=client_id,
        client_secret=client_secret,
        token_uri="https://oauth2.googleapis.com/token",
        scopes=scopes,
    )
    if not creds.valid:
        timeout = get_gcal_timeout_sec()
        refresh_request = GoogleRequest()
        creds.refresh(functools.partial(refresh_request.__call__, timeout=timeout))
    return creds


def email_to_slack_user(slack_client: WebClient, email: str) -> str | None:
    try:
        resp = slack_client.users_lookupByEmail(email=email)
        return (resp.get("user") or {}).get("id")
    except SlackApiError as exc:
        logger.warning(
            "slack lookupByEmail failed: %s", exc.response.get("error")
        )
        return None


class GoogleCalendarDutyProvider(DutyProvider):
    def __init__(self, slack_client: WebClient) -> None:
        self._slack = slack_client

    def _credentials(self) -> Credentials | None:
        return build_google_oauth_credentials(scopes=SCOPES)

    def _email_to_slack_user(self, email: str) -> str | None:
        return email_to_slack_user(self._slack, email)

    def build_service(self) -> Any:
        creds = self._credentials()
        if creds is None:
            return None
        timeout = get_gcal_timeout_sec()
        authed_http = google_auth_httplib2.AuthorizedHttp(
            creds, http=httplib2.Http(timeout=timeout)
        )
        return build("calendar", "v3", http=authed_http, cache_discovery=False)

    def get_current_duty(self, team: Team, calendar_id: str | None = None, *, role: str = "default") -> str | None:
        if not calendar_id:
            return None

        try:
            service = self.build_service()
            if service is None:
                return None
            now = timezone.now()
            # Include all-day events even when the team's and calendar's time zones differ.
            response = service.events().list(
                calendarId=calendar_id,
                timeMin=(now - timedelta(hours=26)).isoformat(),
                timeMax=(now + timedelta(hours=26)).isoformat(),
                singleEvents=True, orderBy="startTime", maxResults=2500,
            ).execute(num_retries=1)
        except (*_GCAL_NETWORK_ERRORS, GoogleAuthError) as exc:
            logger.warning("gcal: lookup failed team=%s kind=%s", team.trigger, type(exc).__name__)
            return None

        if response.get("nextPageToken"):
            logger.warning("gcal: incomplete calendar response team=%s", team.trigger)
            return None

        match = None
        for event in response.get("items", []):
            try:
                if event.get("status") == "cancelled" or not _event_covers_now(event, now, team.duty_tz):
                    continue
                assignment = _event_assignment(event, {}, "")
            except (ValueError, TypeError, OverflowError):
                continue
            if assignment.role != role:
                continue
            if match is not None:
                logger.warning("gcal: ambiguous active role team=%s role=%s", team.trigger, role)
                return None
            match = event, assignment

        if match is None:
            logger.info("gcal: no active event team=%s role=%s", team.trigger, role)
            return None
        event, assignment = match
        slack_uid, email = _extract_id_from_description(assignment.description)
        if slack_uid:
            return slack_uid
        if email:
            return self._email_to_slack_user(email)
        if assignment.explicit_role:
            return None
        # Old calendars without a contact in the description use a guest or organizer.
        attendee = next(
            (a["email"] for a in event.get("attendees") or [] if a.get("email") and not a.get("self")), None,
        )
        fallback = attendee or (event.get("organizer") or {}).get("email")
        return self._email_to_slack_user(fallback) if fallback else None


def build_default(slack_client: WebClient) -> DutyProvider:
    """Return an empty provider if OAuth is not configured."""
    from core.services.duty.base import NullDutyProvider

    if os.getenv("GOOGLE_REFRESH_TOKEN"):
        return GoogleCalendarDutyProvider(slack_client)
    return NullDutyProvider()
