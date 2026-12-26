"""Write request metrics to a file."""

from __future__ import annotations

import csv
from datetime import datetime
from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.utils import timezone

from core.models import Request
from core.services.analytics import reporting_queryset
from core.services.slack_text import csv_safe


class Command(BaseCommand):
    help = "Export requests as CSV."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--out", required=True, help="Destination CSV path")
        parser.add_argument("--from", dest="date_from", default=None, help="Start date (ISO, inclusive)")
        parser.add_argument("--to", dest="date_to", default=None, help="End date (ISO, exclusive)")
        parser.add_argument("--team", default=None, help="Team command word without the prefix")

    def handle(self, *args: Any, **opts: Any) -> None:
        qs = Request.objects.all().select_related("team", "zone", "intake_path").order_by("created_at")

        if opts.get("date_from"):
            qs = qs.filter(created_at__gte=_parse_date(opts["date_from"]))
        if opts.get("date_to"):
            qs = qs.filter(created_at__lt=_parse_date(opts["date_to"]))
        if opts.get("team"):
            qs = qs.filter(team__trigger=opts["team"])

        report = reporting_queryset(qs)
        path = opts["out"]
        count = 0
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow([
                "id",
                "team",
                "zone",
                "urgency",
                "status",
                "author_user_id",
                "author_name",
                "author_department",
                "duty_user_id",
                "question_text",
                "created_at",
                "answered_at",
                "closed_at",
                "sla_deadline",
                "sla_breach_notified_at",
                "answered_by_user_id", "first_response_seconds",
                "resolution_workflow", "assignee_user_id", "work_period", "resolved_at",
                "resolved_by_user_id", "resolution_ts", "cancellation_reason",
                "resolution_count", "resolution_seconds", "historical_sla_breach",
            ])
            for r in report.iterator():
                writer.writerow([
                    r.id,
                    csv_safe(r.team.trigger if r.team_id else ""),
                    csv_safe(r.zone.name if r.zone else (r.intake_path.name if r.intake_path else "")),
                    r.urgency,
                    r.status,
                    r.author_user_id,
                    csv_safe(r.author_name),
                    csv_safe(r.author_department),
                    r.duty_user_id,
                    csv_safe((r.question_text or "").replace("\n", " ").replace("\r", " ")),
                    r.created_at.isoformat() if r.created_at else "",
                    r.answered_at.isoformat() if r.answered_at else "",
                    r.closed_at.isoformat() if r.closed_at else "",
                    r.sla_deadline.isoformat() if r.sla_deadline else "",
                    r.sla_breach_notified_at.isoformat() if r.sla_breach_notified_at else "",
                    csv_safe(r.answered_by_user_id),
                    r.first_response_seconds if r.first_response_seconds is not None else "",
                    r.resolution_workflow, csv_safe(r.assignee_user_id), r.work_period,
                    r.resolved_at.isoformat() if r.resolved_at else "",
                    csv_safe(r.resolved_by_user_id), csv_safe(r.resolution_ts), csv_safe(r.cancellation_reason),
                    r._resolution_count, r._resolution_seconds if r._resolution_seconds is not None else "",
                    r._historical_breach if r.resolution_workflow else "",
                ])
                count += 1

        self.stdout.write(self.style.SUCCESS(f"Exported {count} rows to {path}"))


def _parse_date(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw)
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt
