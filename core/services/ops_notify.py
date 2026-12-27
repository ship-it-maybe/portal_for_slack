"""Send operational alerts and a weekly digest to the configured Slack channel."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.core.cache import cache
from django.db.models import F, Q
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy
from slack_sdk.errors import SlackApiError, SlackRequestError
from slack_sdk.web import WebClient

from core.health import check_db, check_redis, redis_auth_error
from core.models import (
    BotSettings,
    MirrorEvent,
    MirrorFilesStatus,
    MirrorTextStatus,
    ProcessedEvent,
    Request,
    RequestStatus,
    SLANotificationReceipt,
    Team,
)
from core.services import analytics
from core.services.slack_permalink import internal_thread_permalink, source_thread_permalink
from core.services.working_hours import is_sla_breach_effective

logger = logging.getLogger("support_comms.ops")

ALERT_DEDUP_SEC = 6 * 3600
DIGEST_DAYS = 7
SNAPSHOT_WINDOW_DAYS = 90
ORPHAN_MIRROR_MINUTES = 10
MIRROR_FILES_FAILED_HOURS = 24
SLA_STUCK_HOURS = 2
SLA_STUCK_SCAN_LIMIT = 500
SLA_STUCK_LIST_LIMIT = 10
STALE_PROCESSED_HOURS = 48
STALE_PROCESSED_THRESHOLD = 100
QUIET_TEAM_DAYS = 7

DELIVERY_KIND_LABELS: dict[str, Any] = {
    "mirror_schedule": _lazy("queuing the mirror for delivery"),
    "mirror_text": _lazy("text mirror (source → internal)"),
    "mirror_files": _lazy("attachment mirror (source → internal)"),
    "mirror_fetch": _lazy("reading the source message"),
    "mirror_unexpected": _lazy("unexpected mirror delivery failure"),
    "answer": _lazy("answer to the source thread"),
    "clarify": _lazy("clarification to the source thread"),
    "create_internal": _lazy("creating the internal card"),
}


@dataclass(frozen=True)
class HealthIssue:
    key: str
    severity: str  # "critical" | "warning"
    message: str
    count: int | None = None


def get_ops_alert_channel_id() -> str:
    channel = (BotSettings.load().ops_alert_channel_id or "").strip()
    if channel:
        return channel
    return (os.getenv("OPS_ALERT_CHANNEL_ID") or "").strip()


def ops_alerts_enabled() -> bool:
    if BotSettings.load().ops_alerts_enabled:
        return True
    return (os.getenv("OPS_ALERTS_ENABLED", "").lower() in ("1", "true", "yes"))


def ops_digest_enabled() -> bool:
    if BotSettings.load().ops_digest_enabled:
        return True
    return (os.getenv("OPS_DIGEST_ENABLED", "").lower() in ("1", "true", "yes"))


def collect_health_issues(*, now: datetime | None = None) -> list[HealthIssue]:
    now = now or timezone.now()
    issues: list[HealthIssue] = []

    if not check_db():
        issues.append(
            HealthIssue(
                "db_down", "critical", _("PostgreSQL is unavailable (readiness check failed).")
            )
        )

    # NOAUTH/WRONGPASS is a separate, more specific cause of Redis being
    # unreachable (REDIS_PASSWORD missing/wrong while requirepass is enabled),
    # not a plain network outage. Check it FIRST, and if we catch an auth
    # error, don't also raise a generic redis_down — it's the same underlying
    # failure, no need to duplicate the alert.
    auth_exc = redis_auth_error()
    if auth_exc is not None:
        issues.append(
            HealthIssue(
                "redis_noauth",
                "critical",
                _("Redis requires AUTH, and REDIS_PASSWORD is not configured/incorrect."),
            )
        )
    elif not check_redis():
        issues.append(
            HealthIssue("redis_down", "critical", _("Redis is unavailable (cache ping failed)."))
        )

    orphan_cutoff = now - timedelta(minutes=ORPHAN_MIRROR_MINUTES)
    orphan_count = (
        MirrorEvent.objects.filter(dst_ts="", created_at__lt=orphan_cutoff)
        .exclude(text_status__in=(MirrorTextStatus.FAILED, MirrorTextStatus.SKIPPED))
        .count()
    )
    if orphan_count:
        issues.append(
            HealthIssue(
                "orphan_mirror",
                "warning",
                _("Dangling mirror reservations (dst_ts empty >%(minutes)s min).")
                % {"minutes": ORPHAN_MIRROR_MINUTES},
                orphan_count,
            )
        )

    failed_files_cutoff = now - timedelta(hours=MIRROR_FILES_FAILED_HOURS)
    failed_files = (
        MirrorEvent.objects.filter(
            files_status=MirrorFilesStatus.FAILED,
            created_at__gte=failed_files_cutoff,
        )
        .exclude(request__status=RequestStatus.CLOSED)
        .count()
    )
    if failed_files:
        issues.append(
            HealthIssue(
                "mirror_files_failed",
                "warning",
                _("Mirror: attachments not copied after retries."),
                failed_files,
            )
        )

    sla_cutoff = now - timedelta(hours=SLA_STUCK_HOURS)
    sla_stuck = [
        req
        for req in Request.objects.filter(
            status=RequestStatus.OPEN,
            sla_deadline__lte=sla_cutoff,
            sla_breach_notified_at__isnull=True,
        ).select_related("team").order_by("id")[:SLA_STUCK_SCAN_LIMIT]
        if is_sla_breach_effective(req.urgency, team=req.team, now=now)
    ]
    if sla_stuck:
        shown = ", ".join(f"#{r.id} ({r.team.trigger})" for r in sla_stuck[:SLA_STUCK_LIST_LIMIT])
        if len(sla_stuck) > SLA_STUCK_LIST_LIMIT:
            shown += _(" and %(rest)s more") % {"rest": len(sla_stuck) - SLA_STUCK_LIST_LIMIT}
        issues.append(
            HealthIssue(
                "sla_tick_stuck",
                "warning",
                _(
                    "Overdue OPEN requests without sla_breach_notified_at "
                    "(>%(hours)sh): %(items)s"
                )
                % {"hours": SLA_STUCK_HOURS, "items": shown},
                len(sla_stuck),
            )
        )

    from core.services.sla_notifications import STALE_AFTER

    receipts = SLANotificationReceipt.objects.filter(
        request__status=RequestStatus.OPEN,
        work_period=F("request__work_period"),
        request__sla_breach_notified_at__isnull=True,
    )
    stale_destination = (
        Q(recipient="team") & (
            ~Q(channel_id=F("request__internal_channel_id"))
            | Q(request__single_channel=False) & ~Q(thread_ts=F("request__internal_thread_ts"))
            | Q(request__single_channel=True) & ~Q(thread_ts=F("request__source_root_ts"))
        )
        | Q(recipient="author") & (
            ~Q(channel_id=F("request__source_channel_id")) | ~Q(thread_ts=F("request__source_root_ts"))
            | Q(request__single_channel=True)
        )
    )
    for key, condition, instruction in (
        ("sla_delivery_unconfirmed", Q(status="uncertain") | Q(
            status="sending", claimed_at__lte=now - STALE_AFTER,
        ), _("Delivery is unconfirmed. Reconcile the stored message metadata; do not resend.")),
        ("sla_delivery_declined", Q(status="failed"), _(
            "Slack declined delivery. Repair access, then explicitly retry the declined receipt."
        )),
        ("sla_delivery_stale", ~Q(deadline=F("request__sla_deadline")) | stale_destination, _(
            "The notification snapshot differs from the current request. Verify the stored destination and deadline "
            "before recovery; do not resend a confirmed or unconfirmed notification."
        )),
    ):
        affected = receipts.filter(condition)
        count = affected.count()
        if count:
            shown = ", ".join(
                f"#{r.request_id}/{r.recipient} (receipt {r.pk}, {r.error_code or r.status})"
                for r in affected.order_by("pk")[:SLA_STUCK_LIST_LIMIT]
            )
            issues.append(HealthIssue(key, "warning", f"{instruction} {shown}", count))

    stale_cutoff = now - timedelta(hours=STALE_PROCESSED_HOURS)
    stale_processed = ProcessedEvent.objects.filter(processed_at__lt=stale_cutoff).count()
    if stale_processed >= STALE_PROCESSED_THRESHOLD:
        issues.append(
            HealthIssue(
                "processed_events_gc",
                "warning",
                _("Old ProcessedEvent rows (>%(hours)sh) — cleanup may not be running.")
                % {"hours": STALE_PROCESSED_HOURS},
                stale_processed,
            )
        )

    if Team.objects.filter(is_active=True).exists():
        quiet_cutoff = now - timedelta(days=QUIET_TEAM_DAYS)
        if not Request.objects.filter(created_at__gte=quiet_cutoff).exists():
            issues.append(
                HealthIssue(
                    "no_recent_requests",
                    "warning",
                    _("No new requests in %(days)s days while teams are active.")
                    % {"days": QUIET_TEAM_DAYS},
                )
            )

    return issues


def build_health_alert_text(issues: list[HealthIssue]) -> str:
    lines = [_(":rotating_light: *portal-for-slack — operational alert*")]
    for issue in issues:
        icon = ":red_circle:" if issue.severity == "critical" else ":large_yellow_circle:"
        suffix = f" (×{issue.count})" if issue.count is not None else ""
        lines.append(f"{icon} {issue.message}{suffix}")
    return "\n".join(lines)


def build_weekly_digest_text(*, now: datetime | None = None) -> str:
    now = now or timezone.now()
    today = timezone.localdate(now)
    d_from = today - timedelta(days=DIGEST_DAYS - 1)
    qs = analytics.filter_period(Request.objects.all(), d_from, today)
    agg = analytics.summary(qs, now=now)
    snapshot_from = today - timedelta(days=SNAPSHOT_WINDOW_DAYS - 1)
    snapshot_qs = analytics.filter_period(Request.objects.all(), snapshot_from, today)
    snapshot = analytics.summary(snapshot_qs, now=now)
    teams = analytics.team_load(qs, now=now)

    active_teams = Team.objects.filter(is_active=True).count()

    median_frs = agg.get("median_frs")
    median_str = _format_seconds(median_frs) if median_frs is not None else "—"
    compliance = agg.get("sla_compliance_pct")
    compliance_str = f"{compliance:.0f}%" if compliance is not None else "—"

    period_total = agg.get("total", 0)
    period_open = agg.get("open", 0)
    period_answered = agg.get("answered", 0)
    period_closed = agg.get("closed", 0)

    snap_total = snapshot.get("total", 0)
    snap_open = snapshot.get("open", 0)
    snap_answered = snapshot.get("answered", 0)
    snap_closed = snapshot.get("closed", 0)

    lines = [
        _(":bar_chart: *portal-for-slack — %(days)s-day summary* (%(from)s … %(to)s)")
        % {"days": DIGEST_DAYS, "from": d_from.isoformat(), "to": today.isoformat()},
        _("• Active teams: *%(count)s*") % {"count": active_teams},
        _(
            "• Created in period: *%(total)s* "
            "(open: *%(open)s*, answered: *%(answered)s*, closed: *%(closed)s*)"
        )
        % {
            "total": period_total,
            "open": period_open,
            "answered": period_answered,
            "closed": period_closed,
        },
        _(
            "• Currently in the system (total): *%(total)s* "
            "(open: *%(open)s*, answered: *%(answered)s*, closed: *%(closed)s*)"
        )
        % {
            "total": snap_total,
            "open": snap_open,
            "answered": snap_answered,
            "closed": snap_closed,
        },
        _("• Urgent / normal in period: *%(urgent)s* / *%(normal)s*")
        % {"urgent": agg.get("urgent", 0), "normal": agg.get("normal", 0)},
        _("• Median first response: *%(median)s*") % {"median": median_str},
        _("• SLA compliance: *%(compliance)s* (breached: *%(breached)s*)")
        % {"compliance": compliance_str, "breached": agg.get("breached", 0)},
    ]

    if teams:
        lines.append("")
        lines.append(_("*By team (created in period):*"))
        for row in teams[:8]:
            trigger = row.get("team__trigger") or "?"
            lines.append(
                _(
                    "• `%(trigger)s`: %(total)s "
                    "(open %(open)s, answered %(answered)s, closed %(closed)s)"
                )
                % {
                    "trigger": trigger,
                    "total": row.get("total", 0),
                    "open": row.get("open", 0),
                    "answered": row.get("answered", 0),
                    "closed": row.get("closed", 0),
                }
            )
        if len(teams) > 8:
            lines.append(_("_…and %(count)s more team(s)_") % {"count": len(teams) - 8})

    return "\n".join(lines)


def _alert_dedup_cache_key(issue_key: str) -> str:
    return f"ops:alert:sent:{issue_key}"


def should_send_alert(issue_key: str) -> bool:
    """Check whether this alert is still inside its suppression window."""
    try:
        return not cache.get(_alert_dedup_cache_key(issue_key))
    except Exception as exc:  # noqa: BLE001
        logger.warning("ops alert dedup cache failed: %s — sending anyway", exc)
        return True


def mark_alert_sent(issue_key: str) -> None:
    try:
        cache.set(_alert_dedup_cache_key(issue_key), 1, ALERT_DEDUP_SEC)
    except Exception as exc:  # noqa: BLE001
        logger.warning("ops alert dedup mark failed: %s", exc)


def send_ops_slack_message(client: WebClient, channel_id: str, text: str) -> bool:
    if not channel_id:
        logger.warning("ops notify: channel not configured — skip")
        return False
    try:
        client.chat_postMessage(
            channel=channel_id,
            text=text,
            unfurl_links=False,
            unfurl_media=False,
        )
        return True
    except SlackApiError as exc:
        logger.error(
            "ops notify post failed channel=%s: %s",
            channel_id,
            exc.response.get("error"),
        )
        return False
    except (SlackRequestError, OSError) as exc:
        logger.error("ops notify transport failed channel=%s type=%s", channel_id, type(exc).__name__)
        return False


def run_health_notifications(client: WebClient, *, channel_id: str | None = None) -> int:
    if not ops_alerts_enabled():
        logger.debug("ops health: disabled")
        return 0
    channel = (channel_id or get_ops_alert_channel_id()).strip()
    if not channel:
        logger.warning("ops health: no channel configured")
        return 0

    issues = collect_health_issues()
    if not issues:
        return 0

    sent = 0
    for issue in issues:
        # Keep the finding in logs even if Slack notifications are disabled or throttled.
        log = logger.error if issue.severity == "critical" else logger.warning
        log(
            "health issue: key=%s severity=%s count=%s — %s",
            issue.key, issue.severity, issue.count if issue.count is not None else "—",
            issue.message,
        )
        if not should_send_alert(issue.key):
            continue
        text = build_health_alert_text([issue])
        if send_ops_slack_message(client, channel, text):
            mark_alert_sent(issue.key)
            sent += 1
    return sent


def build_delivery_failure_alert_text(
    req: Request,
    error: str,
    *,
    kind: str,
    mirror_event_id: int | None = None,
    mev: MirrorEvent | None = None,
) -> str:
    kind_label = DELIVERY_KIND_LABELS.get(kind, kind)
    source_link = source_thread_permalink(req)
    internal_link = internal_thread_permalink(req)

    lines = [
        _(":warning: *portal-for-slack — message not delivered*"),
        _("• Failure: *%(kind)s*") % {"kind": kind_label},
        _("• Request: *#%(id)s*") % {"id": req.id},
    ]
    if mirror_event_id is not None:
        lines.append(_("• MirrorEvent: `%(id)s`") % {"id": mirror_event_id})
    lines.append(_("• Source thread (client): <%(link)s|open>") % {"link": source_link})
    if internal_link:
        lines.append(_("• Internal thread (team): <%(link)s|open>") % {"link": internal_link})
    else:
        lines.append(_("• Internal thread (team): _(not created yet)_"))

    if mev is not None:
        lines.extend(
            [
                _("• Direction: `%(direction)s`") % {"direction": mev.direction},
                _("• Text: status `%(status)s` → ts `%(ts)s`")
                % {"status": mev.text_status or "—", "ts": mev.dst_ts or "—"},
                _("• Attachments: status `%(status)s`") % {"status": mev.files_status or "—"},
                _("• Expected file_id: %(ids)s")
                % {"ids": ", ".join(mev.expected_file_ids) or "—"},
                _("• Copied: %(ids)s") % {"ids": ", ".join(mev.files_uploaded) or "—"},
                _("• Attempts text/files: %(text)s/%(files)s")
                % {"text": mev.text_attempts, "files": mev.files_attempts},
            ]
        )

    lines.append(_("• Error: %(error)s") % {"error": error})
    return "\n".join(lines)


def _infer_mirror_failure_kind(mev: MirrorEvent, error: str) -> str:
    if "canonical message not found" in error:
        return "mirror_fetch"
    if mev.files_status == MirrorFilesStatus.FAILED or (
        mev.files_error and mev.text_status == MirrorTextStatus.OK
    ):
        return "mirror_files"
    if error.startswith("text:") or mev.text_status == MirrorTextStatus.FAILED:
        return "mirror_text"
    if mev.files_error or "pending:" in error:
        return "mirror_files"
    return "mirror_text"


def build_mirror_failure_alert_text(mev: MirrorEvent, error: str) -> str:
    kind = _infer_mirror_failure_kind(mev, error)
    return build_delivery_failure_alert_text(
        mev.request,
        error,
        kind=kind,
        mirror_event_id=mev.id,
        mev=mev,
    )


def _delivery_failure_dedup_key(
    kind: str,
    req: Request,
    *,
    mirror_event_id: int | None = None,
) -> str:
    if mirror_event_id is not None:
        return f"mirror_fail:{mirror_event_id}"
    if kind == "create_internal":
        return f"delivery_fail:create:{req.source_channel_id}:{req.source_root_ts}"
    return f"delivery_fail:{kind}:{req.id}"


def notify_delivery_failure(
    client: WebClient,
    req: Request,
    error: str,
    *,
    kind: str,
    mirror_event_id: int | None = None,
) -> bool:
    if not ops_alerts_enabled():
        logger.debug("delivery failure alert: disabled kind=%s req=%s", kind, req.id)
        return False
    channel = get_ops_alert_channel_id()
    if not channel:
        logger.warning("delivery failure alert: no channel configured")
        return False
    dedup_key = _delivery_failure_dedup_key(kind, req, mirror_event_id=mirror_event_id)
    if not should_send_alert(dedup_key):
        return False
    text = build_delivery_failure_alert_text(
        req,
        error,
        kind=kind,
        mirror_event_id=mirror_event_id,
    )
    ok = send_ops_slack_message(client, channel, text)
    if ok:
        mark_alert_sent(dedup_key)
    return ok


def notify_mirror_schedule_failure(
    client: WebClient,
    mirror_event_id: int,
    error: str,
) -> bool:
    """Report a failure to enqueue delivery before a worker can retry it."""
    mev = (
        MirrorEvent.objects.select_related("request", "request__team")
        .filter(pk=mirror_event_id)
        .first()
    )
    if mev is None:
        logger.warning(
            "mirror schedule failure alert: MirrorEvent %s not found", mirror_event_id
        )
        return False
    return notify_delivery_failure(
        client,
        mev.request,
        error,
        kind="mirror_schedule",
        mirror_event_id=mirror_event_id,
    )


def notify_mirror_failure(client: WebClient, mev: MirrorEvent, error: str) -> bool:
    if not ops_alerts_enabled():
        logger.debug("mirror failure alert: disabled")
        return False
    channel = get_ops_alert_channel_id()
    if not channel:
        logger.warning("mirror failure alert: no channel configured")
        return False
    dedup_key = f"mirror_fail:{mev.id}"
    if not should_send_alert(dedup_key):
        return False
    text = build_mirror_failure_alert_text(mev, error)
    ok = send_ops_slack_message(client, channel, text)
    if ok:
        mark_alert_sent(dedup_key)
    return ok


def notify_mirror_unexpected_failure(
    client: WebClient,
    mirror_event_id: int,
    error: str,
) -> bool:
    if not ops_alerts_enabled():
        logger.debug("mirror crash alert: disabled id=%s", mirror_event_id)
        return False
    channel = get_ops_alert_channel_id()
    if not channel:
        logger.warning("mirror crash alert: no channel configured")
        return False
    mev = (
        MirrorEvent.objects.select_related("request", "request__team")
        .filter(pk=mirror_event_id)
        .first()
    )
    if mev is None:
        logger.warning("mirror crash alert: MirrorEvent %s not found", mirror_event_id)
        return False
    dedup_key = f"mirror_crash:{mirror_event_id}"
    if not should_send_alert(dedup_key):
        return False
    text = build_delivery_failure_alert_text(
        mev.request,
        error,
        kind="mirror_unexpected",
        mirror_event_id=mirror_event_id,
        mev=mev,
    )
    ok = send_ops_slack_message(client, channel, text)
    if ok:
        mark_alert_sent(dedup_key)
    return ok


def run_weekly_digest(client: WebClient, *, channel_id: str | None = None) -> bool:
    if not ops_digest_enabled():
        logger.debug("ops digest: disabled")
        return False
    channel = (channel_id or get_ops_alert_channel_id()).strip()
    if not channel:
        logger.warning("ops digest: no channel configured")
        return False
    text = build_weekly_digest_text()
    return send_ops_slack_message(client, channel, text)


def _format_seconds(value: Any) -> str:
    try:
        sec = int(float(value))
    except (TypeError, ValueError):
        return "—"
    if sec < 60:
        return _("%(sec)ss") % {"sec": sec}
    minutes, rem = divmod(sec, 60)
    if minutes < 60:
        return _("%(min)sm %(sec)ss") % {"min": minutes, "sec": rem}
    hours, rem_m = divmod(minutes, 60)
    return _("%(hour)sh %(min)sm") % {"hour": hours, "min": rem_m}
