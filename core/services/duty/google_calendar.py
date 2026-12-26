"""Look up on-call contacts in Google Calendar."""

from __future__ import annotations

import functools
import logging
import os
import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import socket

import google_auth_httplib2
import httplib2
from django.utils import timezone
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from core.models import Team
from core.services.duty.base import DutyProvider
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


def _parse_event_dt(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def _event_covers_now(event: dict, now: datetime, team_tz: str) -> bool:
    start = event.get("start") or {}
    end = event.get("end") or {}
    try:
        tz = ZoneInfo(team_tz or "UTC")
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("UTC")

    if start.get("date"):
        start_d = date.fromisoformat(start["date"])
        end_d = date.fromisoformat(end.get("date") or start["date"])
        today = now.astimezone(tz).date()
        return start_d <= today < end_d

    start_raw = start.get("dateTime")
    end_raw = end.get("dateTime")
    if not start_raw or not end_raw:
        return False
    start_dt = _parse_event_dt(start_raw)
    end_dt = _parse_event_dt(end_raw)
    return start_dt <= now <= end_dt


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
            "slack lookupByEmail failed for %s: %s", email, exc.response.get("error")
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

    def get_current_duty(self, team: Team, calendar_id: str | None = None) -> str | None:
        cal_id = calendar_id
        if not cal_id:
            logger.info("gcal: team=%s has no calendar resolved for this request", team.trigger)
            return None

        try:
            creds = self._credentials()
        except GoogleAuthError as exc:
            logger.error("gcal: Google auth failed (check GOOGLE_* credentials): %s", exc)
            return None
        if creds is None:
            logger.info("gcal: GOOGLE_* env not configured — skipping duty lookup")
            return None

        try:
            timeout = get_gcal_timeout_sec()
            authed_http = google_auth_httplib2.AuthorizedHttp(
                creds, http=httplib2.Http(timeout=timeout)
            )
            service = build("calendar", "v3", http=authed_http, cache_discovery=False)
            team_tz = team.duty_tz or "UTC"
            now = timezone.now()
            time_min = (now - timedelta(hours=26)).isoformat()
            time_max = (now + timedelta(hours=26)).isoformat()

            events_resp = (
                service.events()
                .list(
                    calendarId=cal_id,
                    timeMin=time_min,
                    timeMax=time_max,
                    singleEvents=True,
                    orderBy="startTime",
                    maxResults=25,
                )
                .execute(num_retries=1)
            )
        except _GCAL_NETWORK_ERRORS as exc:
            logger.warning("gcal fetch failed for team=%s: %s", team.trigger, exc)
            return None
        except GoogleAuthError as exc:
            logger.error("gcal: Google auth failed while fetching events for team=%s: %s", team.trigger, exc)
            return None

        items = events_resp.get("items", [])
        logger.info(
            "gcal: team=%s calendar=%s events_now=%d",
            team.trigger,
            cal_id,
            len(items),
        )

        for event in items:
            if not _event_covers_now(event, now, team_tz):
                continue

            ev_summary = event.get("summary", "")

            slack_uid, email = _extract_id_from_description(event.get("description"))
            if slack_uid:
                from core.services.log_redact import pseudonymize

                logger.info(
                    "gcal: matched duty via slack_id in description team=%s event=%r uid=%s",
                    team.trigger, ev_summary, pseudonymize(slack_uid),
                )
                return slack_uid
            if email:
                if uid := self._email_to_slack_user(email):
                    logger.info(
                        "gcal: matched duty via email in description team=%s event=%r email=%s uid=%s",
                        team.trigger, ev_summary, email, uid,
                    )
                    return uid
                logger.info(
                    "gcal: email in description did not map to Slack user team=%s event=%r email=%s",
                    team.trigger, ev_summary, email,
                )

            fallback_email = None
            for a in event.get("attendees") or []:
                cand = a.get("email")
                if cand and not a.get("self"):
                    fallback_email = cand
                    break
            if not fallback_email:
                fallback_email = (event.get("organizer") or {}).get("email")

            if fallback_email:
                if uid := self._email_to_slack_user(fallback_email):
                    logger.info(
                        "gcal: matched duty via attendee/organizer email team=%s event=%r email=%s uid=%s",
                        team.trigger, ev_summary, fallback_email, uid,
                    )
                    return uid
                logger.info(
                    "gcal: attendee/organizer email did not map to Slack user team=%s event=%r email=%s",
                    team.trigger, ev_summary, fallback_email,
                )
            else:
                logger.info(
                    "gcal: active event has no Slack ID/email team=%s event=%r desc=%r",
                    team.trigger,
                    ev_summary,
                    (event.get("description") or "")[:120],
                )

        logger.info(
            "gcal: no duty matched for team=%s calendar=%s (events=%d)",
            team.trigger,
            cal_id,
            len(items),
        )
        return None


def build_default(slack_client: WebClient) -> DutyProvider:
    """Return an empty provider if OAuth is not configured."""
    from core.services.duty.base import NullDutyProvider

    if os.getenv("GOOGLE_REFRESH_TOKEN"):
        return GoogleCalendarDutyProvider(slack_client)
    return NullDutyProvider()
