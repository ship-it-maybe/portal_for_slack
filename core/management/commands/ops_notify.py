"""Send an operations notification on demand."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from core.services.ops_notify import (
    build_health_alert_text,
    build_mirror_failure_alert_text,
    build_weekly_digest_text,
    collect_health_issues,
    get_ops_alert_channel_id,
    ops_alerts_enabled,
    ops_digest_enabled,
    run_health_notifications,
    run_weekly_digest,
    send_ops_slack_message,
)
from core.slack_client import slack_client


class Command(BaseCommand):
    help = "Send health alerts or a weekly digest to Slack."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--health",
            action="store_true",
            help="Check service health and alert on problems.",
        )
        parser.add_argument(
            "--digest",
            action="store_true",
            help="Send the weekly digest.",
        )
        parser.add_argument(
            "--channel",
            default="",
            help="Override the configured Slack channel ID.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview the message without posting to Slack.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Send even if alerts are disabled.",
        )
        parser.add_argument(
            "--test-mirror-alert",
            action="store_true",
            help="Send a test delivery alert.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        for stream in (self.stdout, self.stderr):
            inner = getattr(stream, "_out", None)
            reconfigure = getattr(inner, "reconfigure", None)
            if callable(reconfigure):
                try:
                    reconfigure(encoding="utf-8", errors="replace")
                except Exception:  # noqa: BLE001
                    pass

        do_health = options["health"]
        do_digest = options["digest"]
        do_mirror_test = options["test_mirror_alert"]
        if not do_health and not do_digest and not do_mirror_test:
            do_health = True
            do_digest = True

        channel = (options["channel"] or get_ops_alert_channel_id()).strip()
        dry = options["dry_run"]
        force = options["force"]

        self.stdout.write(f"channel={channel or '(not set)'}")
        self.stdout.write(
            f"alerts_enabled={ops_alerts_enabled()} digest_enabled={ops_digest_enabled()}"
        )

        if do_health:
            issues = collect_health_issues()
            if issues:
                text = build_health_alert_text(issues)
                self.stdout.write(self.style.WARNING("--- health ---"))
                self.stdout.write(text)
                if not dry and channel and (force or ops_alerts_enabled()):
                    if force and issues:
                        send_ops_slack_message(
                            slack_client, channel, build_health_alert_text(issues)
                        )
                        self.stdout.write(self.style.SUCCESS("health alert sent (force)"))
                    elif not force:
                        n = run_health_notifications(slack_client, channel_id=channel)
                        self.stdout.write(self.style.SUCCESS(f"health alerts sent: {n}"))
                elif not dry:
                    self.stdout.write("health: skip send (disabled or no channel)")
            else:
                self.stdout.write(self.style.SUCCESS("health: all checks passed"))

        if do_digest:
            text = build_weekly_digest_text()
            self.stdout.write(self.style.NOTICE("--- digest ---"))
            self.stdout.write(text)
            if not dry and channel and (force or ops_digest_enabled()):
                if force:
                    ok = send_ops_slack_message(slack_client, channel, text)
                else:
                    ok = run_weekly_digest(slack_client, channel_id=channel)
                if ok:
                    self.stdout.write(self.style.SUCCESS("digest sent"))
                else:
                    self.stdout.write(self.style.ERROR("digest send failed"))
            elif not dry:
                self.stdout.write("digest: skip send (disabled or no channel)")

        if do_mirror_test:
            from slack_sdk.errors import SlackApiError

            from core.models import MirrorEvent

            mev = MirrorEvent.objects.order_by("-id").first()
            if mev is not None:
                body = build_mirror_failure_alert_text(mev, "smoke test")
            else:
                body = (
                    ":warning: *Portal for Slack — test delivery alert*\n"
                    "This is a test. There are no delivery events in the database."
                )
            text = ":white_check_mark: *ops_notify smoke test*\n" + body
            self.stdout.write(self.style.NOTICE("--- mirror alert test ---"))
            self.stdout.write(text)
            if not dry and channel and (force or ops_alerts_enabled()):
                try:
                    resp = slack_client.chat_postMessage(
                        channel=channel,
                        text=text,
                        unfurl_links=False,
                        unfurl_media=False,
                    )
                    self.stdout.write(
                        self.style.SUCCESS(
                            f"mirror test alert sent ok={resp.get('ok')} "
                            f"ts={resp.get('ts')} channel={resp.get('channel')}"
                        )
                    )
                except SlackApiError as exc:
                    err = exc.response.get("error") if exc.response else str(exc)
                    self.stdout.write(
                        self.style.ERROR(f"mirror test alert failed: {err}")
                    )
            elif not dry:
                self.stdout.write("mirror test: skip send (disabled or no channel)")
