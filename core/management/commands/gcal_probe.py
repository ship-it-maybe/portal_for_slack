"""Check calendar access and show the current shift."""

from __future__ import annotations

import os
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from core.slack_client import slack_client

from core.models import Team
from core.services.duty.google_calendar import SCOPES, _extract_id_from_description


class Command(BaseCommand):
    help = "Probe Google Calendar and show how the duty officer is (or isn't) detected."

    def add_arguments(self, parser):
        parser.add_argument("--trigger", required=True, help="Team command word without the prefix")
        parser.add_argument(
            "--calendar-id",
            default=None,
            help="Google Calendar ID. Defaults to the team's main calendar.",
        )
        parser.add_argument(
            "--hours-back",
            type=int,
            default=1,
            help="Hours to look back (default 1).",
        )
        parser.add_argument(
            "--hours-forward",
            type=int,
            default=0,
            help="Hours to look ahead. Zero uses a one-minute window.",
        )

    def handle(self, *args, **opts):
        trigger = opts["trigger"].lstrip("!?.>^").lower()
        try:
            team = Team.objects.get(trigger=trigger)
        except Team.DoesNotExist:
            raise CommandError(f"Unknown team '{trigger}'") from None

        calendar_id = opts.get("calendar_id")
        if not calendar_id:
            from core.models import DutyCalendar

            cal = (
                DutyCalendar.objects.filter(team=team, is_active=True)
                .order_by("-is_default", "sort_order", "id")
                .first()
            )
            calendar_id = cal.calendar_id if cal else None

        self.stdout.write(f"Team: {team.trigger} (calendar_id={calendar_id or '—'})")

        if not calendar_id:
            self.stdout.write(self.style.WARNING(
                "This team has no duty calendar. Configure one "
                "in the admin or pass --calendar-id."
            ))
            return

        client_id = os.getenv("GOOGLE_CLIENT_ID")
        client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
        refresh_token = os.getenv("GOOGLE_REFRESH_TOKEN")
        if not (client_id and client_secret and refresh_token):
            self.stdout.write(self.style.ERROR(
                "Set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and GOOGLE_REFRESH_TOKEN."
            ))
            return

        creds = Credentials(
            token=os.getenv("GOOGLE_ACCESS_TOKEN") or None,
            refresh_token=refresh_token,
            client_id=client_id,
            client_secret=client_secret,
            token_uri="https://oauth2.googleapis.com/token",
            scopes=SCOPES,
        )
        if not creds.valid:
            creds.refresh(GoogleRequest())

        service = build("calendar", "v3", credentials=creds, cache_discovery=False)
        now = timezone.now()
        hours_back = int(opts["hours_back"])
        hours_forward = int(opts["hours_forward"])
        time_min = (now - timedelta(hours=hours_back)).isoformat()
        time_max = (
            now + timedelta(hours=hours_forward) if hours_forward > 0 else now + timedelta(minutes=1)
        ).isoformat()

        self.stdout.write(f"Window: {time_min}  →  {time_max}")

        resp = (
            service.events()
            .list(
                calendarId=calendar_id,
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=True,
                orderBy="startTime",
                maxResults=25,
            )
            .execute(num_retries=1)
        )

        items = resp.get("items", [])
        self.stdout.write(f"Events returned: {len(items)}")
        if not items:
            self.stdout.write(self.style.WARNING(
                "No events matched this time window.\n"
                "  - Check the shift time and time zone.\n"
                "  - Confirm the configured account can read the calendar.\n"
                "  - Compare calendar_id with Settings → Integrate calendar → Calendar ID."
            ))
            return

        for i, event in enumerate(items, 1):
            self.stdout.write("")
            self.stdout.write(f"--- event #{i} ---")
            self.stdout.write(f"id       : {event.get('id')}")
            self.stdout.write(f"summary  : {event.get('summary')!r}")
            start = event.get("start", {})
            end = event.get("end", {})
            self.stdout.write(f"start    : {start.get('dateTime') or start.get('date')}")
            self.stdout.write(f"end      : {end.get('dateTime') or end.get('date')}")
            self.stdout.write(f"location : {event.get('location')!r}")
            descr = (event.get("description") or "")[:400]
            self.stdout.write(f"desc[:400]: {descr!r}")
            attendees = event.get("attendees") or []
            self.stdout.write(f"attendees: {[a.get('email') for a in attendees]}")
            org = (event.get("organizer") or {}).get("email")
            self.stdout.write(f"organizer: {org}")

            slack_uid, descr_email = _extract_id_from_description(event.get("description"))
            if slack_uid:
                self.stdout.write(self.style.SUCCESS(
                    f"MATCH via 1st description line (Slack ID) → <@{slack_uid}>"
                ))
                continue
            if descr_email:
                try:
                    r = slack_client.users_lookupByEmail(email=descr_email)
                    uid = (r.get("user") or {}).get("id")
                    if uid:
                        self.stdout.write(self.style.SUCCESS(
                            f"MATCH via 1st description line (email {descr_email}) → <@{uid}>"
                        ))
                        continue
                    self.stdout.write(self.style.WARNING(
                        "No Slack user matched the email in the description."
                    ))
                except Exception as exc:  # noqa: BLE001
                    self.stdout.write(self.style.WARNING(
                        f"Slack lookup for the event description failed ({type(exc).__name__})"
                    ))

            email = None
            for a in attendees:
                if a.get("email") and not a.get("self"):
                    email = a["email"]
                    break
            if not email:
                email = org

            if not email:
                self.stdout.write(self.style.WARNING(
                    "No Slack ID or email on the event, attendees or organizer"
                ))
                continue

            try:
                r = slack_client.users_lookupByEmail(email=email)
                uid = (r.get("user") or {}).get("id")
                if uid:
                    self.stdout.write(self.style.SUCCESS(
                        f"MATCH via attendee/organizer email {email} → <@{uid}>"
                    ))
                else:
                    self.stdout.write(self.style.WARNING(
                        "No Slack user matched the email on the event."
                    ))
            except Exception as exc:  # noqa: BLE001
                self.stdout.write(self.style.WARNING(
                    f"Slack lookup for the event failed ({type(exc).__name__})"
                ))

        self.stdout.write("")
        self.stdout.write("Event format for Portal for Slack")
        self.stdout.write("  summary     = role name (optional)")
        self.stdout.write("  description = email or Slack member ID on the first line (U.../W.../<@U...>)")
