"""Retry delivery for a pending mirror event."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from core.models import MirrorEvent
from core.services.mirror_pipeline import run_deliver_mirror, schedule_deliver_mirror
from core.services.ops_notify import (
    build_mirror_failure_alert_text,
    get_ops_alert_channel_id,
    send_ops_slack_message,
)
from core.slack_client import slack_client


class Command(BaseCommand):
    help = "Retry a delivery or send a test alert."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--event-id", type=int, default=0, help="ID MirrorEvent")
        parser.add_argument("--request", type=int, default=0, help="ID Request")
        parser.add_argument(
            "--latest",
            action="store_true",
            help="Use the latest event for --request",
        )
        parser.add_argument(
            "--async",
            dest="use_async",
            action="store_true",
            help="Queue the delivery with Celery",
        )
        parser.add_argument(
            "--test-alert",
            action="store_true",
            help="Send a test delivery alert",
        )
        parser.add_argument(
            "--channel",
            default="",
            help="Slack channel for --test-alert",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview the action without running it",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if options["test_alert"]:
            self._test_alert(options)
            return

        mev = self._resolve_event(options)
        if mev is None:
            raise CommandError("Provide --event-id or --request with --latest")

        self.stdout.write(
            f"MirrorEvent #{mev.id} request=#{mev.request_id} "
            f"text={mev.text_status} files={mev.files_status} src_ts={mev.src_ts}"
        )
        if options["dry_run"]:
            return

        if options["use_async"]:
            schedule_deliver_mirror(mev.id)
            self.stdout.write(self.style.SUCCESS("deliver_mirror scheduled"))
        else:
            run_deliver_mirror(mev.id, slack_client)
            mev.refresh_from_db()
            self.stdout.write(
                self.style.SUCCESS(
                    f"done text={mev.text_status} files={mev.files_status} dst_ts={mev.dst_ts}"
                )
            )

    def _resolve_event(self, options: dict[str, Any]) -> MirrorEvent | None:
        if options["event_id"]:
            return MirrorEvent.objects.filter(pk=options["event_id"]).first()
        if options["request"] and options["latest"]:
            return (
                MirrorEvent.objects.filter(request_id=options["request"])
                .order_by("-created_at")
                .first()
            )
        return None

    def _test_alert(self, options: dict[str, Any]) -> None:
        channel = (options["channel"] or get_ops_alert_channel_id()).strip()
        if not channel:
            raise CommandError("ops channel not configured")

        mev = MirrorEvent.objects.order_by("-id").first()
        if mev is None:
            raise CommandError("no MirrorEvent in DB for test alert template")

        text = build_mirror_failure_alert_text(mev, "smoke test — mirror_retry --test-alert")
        self.stdout.write(text)
        if options["dry_run"]:
            return

        if send_ops_slack_message(
            slack_client,
            channel,
            ":white_check_mark: *mirror_retry smoke test* — ops alerts channel OK.\n" + text,
        ):
            self.stdout.write(self.style.SUCCESS(f"test alert sent to {channel}"))
        else:
            self.stdout.write(self.style.ERROR("test alert send failed"))
