"""Durable, destination-specific deadline notifications without blind retries."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from core.models import Request, RequestStatus, SLANotificationReceipt, SLANotificationScan
from core.services.i18n import bot_language
from core.services.sla_format import build_sla_breach_author_message, format_urgency_label
from core.services.slack_delivery import definite_rejection, find_sent_message, single_attempt
from core.services.slack_profile import format_slack_user_profile_link

logger = logging.getLogger("support_comms.sla")
Status = SLANotificationReceipt.Status
STALE_AFTER = timedelta(minutes=5)
RECHECK_AFTER = timedelta(minutes=10)
MAX_ATTEMPTS = 8
_TS = re.compile(r"\d+\.\d{1,6}")


@transaction.atomic
def scan_overdue(now: datetime, limit: int) -> list[Request]:
    """Reserve at most one bounded page, wrapping around once per traversal."""
    cursor, _created = SLANotificationScan.objects.get_or_create(key="sla")
    cursor = SLANotificationScan.objects.select_for_update().get(pk=cursor.pk)
    qs = Request.objects.filter(
        status=RequestStatus.OPEN, sla_deadline__lte=now, sla_breach_notified_at__isnull=True,
    ).order_by("sla_deadline", "id").select_related("team", "zone")
    after = (Q(sla_deadline__gt=cursor.deadline) | Q(sla_deadline=cursor.deadline, id__gt=cursor.request_id)
             if cursor.deadline else Q())
    page = list((qs.filter(after) if cursor.deadline else qs)[:limit])
    if cursor.deadline and len(page) < limit:
        page.extend(qs.exclude(after)[:limit - len(page)])
    if page:
        cursor.deadline, cursor.request_id = page[-1].sla_deadline, page[-1].pk
        cursor.save(update_fields=["deadline", "request_id"])
    return page


def destinations(req: Request) -> dict[str, tuple[str, str]]:
    """Only a confirmed stored address can authorize a notification."""
    if not req.internal_channel_id or not _TS.fullmatch(req.internal_thread_ts):
        return {}
    if req.single_channel:
        if req.internal_channel_id != req.source_channel_id or not _TS.fullmatch(req.source_root_ts):
            return {}
        return {"team": (req.internal_channel_id, req.source_root_ts)}
    if not req.source_channel_id or not _TS.fullmatch(req.source_root_ts):
        return {}
    if (req.internal_channel_id, req.internal_thread_ts) == (req.source_channel_id, req.source_root_ts):
        return {"team": (req.internal_channel_id, req.internal_thread_ts)}
    return {
        "team": (req.internal_channel_id, req.internal_thread_ts),
        "author": (req.source_channel_id, req.source_root_ts),
    }


def _current(req: Request, receipt: SLANotificationReceipt, now: datetime) -> bool:
    return bool(
        req.status == RequestStatus.OPEN and req.work_period == receipt.work_period
        and req.sla_breach_notified_at is None and req.sla_deadline == receipt.deadline
        and receipt.deadline <= now
        and destinations(req).get(receipt.recipient) == (receipt.channel_id, receipt.thread_ts)
    )


def _metadata(receipt: SLANotificationReceipt) -> dict[str, Any]:
    return {"event_type": "portal_sla_notification", "event_payload": {
        "receipt_id": str(receipt.pk), "request_id": str(receipt.request_id),
        "work_period": str(receipt.work_period), "recipient": receipt.recipient,
    }}


def _text(req: Request, recipient: str) -> str:
    if recipient == "author":
        return (
            _("The deadline for #%(id)s has passed. The team is still working on it.") % {"id": req.pk}
            if req.resolution_workflow else build_sla_breach_author_message(req.pk)
        )
    if req.resolution_workflow:
        return _(':rotating_light: #%(id)s is past its resolution deadline. Assignee: %(owner)s.') % {
            "id": req.pk, "owner": format_slack_user_profile_link(req.owner_id) if req.owner_id else _("the team"),
        }
    return _(':rotating_light: SLA #%(id)s (%(urgency)s). %(duty)s.') % {
        "id": req.pk, "urgency": format_urgency_label(req.urgency),
        "duty": format_slack_user_profile_link(req.duty_user_id, req.duty_user_name)
        if req.duty_user_id else _("the team"),
    }


@transaction.atomic
def _claim(receipt_id: int, now: datetime) -> tuple[SLANotificationReceipt, bool] | None:
    receipt = SLANotificationReceipt.objects.select_for_update().get(pk=receipt_id)
    if receipt.status == Status.SENDING:
        if receipt.claimed_at and receipt.claimed_at > now - STALE_AFTER:
            return None
        receipt.status, receipt.error_code = Status.UNCERTAIN, "stale_in_flight"
        receipt.next_attempt_at = now
    if receipt.status in (Status.SENT, Status.FAILED):
        return None
    if receipt.next_attempt_at and receipt.next_attempt_at > now:
        return None
    reconcile = receipt.status == Status.UNCERTAIN
    receipt.claimed_at = now
    if reconcile:
        receipt.next_attempt_at = now + RECHECK_AFTER
    else:
        receipt.status = Status.SENDING
        receipt.attempts += 1
    receipt.save(update_fields=["status", "claimed_at", "next_attempt_at", "attempts", "error_code"])
    return receipt, reconcile


def _declined(receipt: SLANotificationReceipt, exc: SlackApiError, now: datetime) -> None:
    code = str(exc.response.get("error") or "slack_declined")
    receipt.error_code = code if re.fullmatch(r"[a-z0-9_]{1,80}", code) else "slack_declined"
    if not definite_rejection(exc):
        receipt.status = Status.UNCERTAIN
        receipt.next_attempt_at = now + RECHECK_AFTER
        return
    transient = getattr(exc.response, "status_code", 200) == 429 or code in {
        "ratelimited", "rate_limited", "too_many_requests",
    }
    if transient and receipt.attempts < MAX_ATTEMPTS:
        headers = getattr(exc.response, "headers", {}) or {}
        raw = next((v for k, v in headers.items() if k.lower() == "retry-after"), "60")
        try:
            delay = max(1, int(raw))
            receipt.next_attempt_at = now + timedelta(seconds=delay)
        except (TypeError, ValueError, OverflowError):
            receipt.next_attempt_at = now + timedelta(minutes=1)
        receipt.status = Status.RETRY
    else:
        receipt.status = Status.FAILED


def _save_outcome(receipt: SLANotificationReceipt) -> None:
    receipt.save(update_fields=["status", "next_attempt_at", "sent_at", "message_ts", "error_code"])
    if receipt.status in (Status.FAILED, Status.UNCERTAIN):
        logger.warning("sla delivery needs attention receipt=%s request=%s period=%s recipient=%s state=%s code=%s",
                       receipt.pk, receipt.request_id, receipt.work_period, receipt.recipient,
                       receipt.status, receipt.error_code)


@transaction.atomic
def _deliver(client: WebClient, receipt: SLANotificationReceipt, reconcile: bool, now: datetime) -> None:
    # The claim is already committed. Lock the request during the write so a
    # concurrent close/reopen cannot authorize a stale-period message.
    req = Request.objects.select_for_update().select_related("team").get(pk=receipt.request_id)
    if not _current(req, receipt, now):
        return
    current = SLANotificationReceipt.objects.select_for_update().get(pk=receipt.pk)
    if current.claimed_at != receipt.claimed_at or current.status != receipt.status:
        return
    try:
        if reconcile:
            ts = find_sent_message(client, receipt.channel_id, _metadata(receipt),
                                   thread_ts=receipt.thread_ts, since=receipt.claimed_at or now)
        else:
            with bot_language(req.team):
                response = single_attempt(client).chat_postMessage(
                    channel=receipt.channel_id, thread_ts=receipt.thread_ts,
                    text=_text(req, receipt.recipient), metadata=_metadata(receipt),
                    unfurl_links=False, unfurl_media=False,
                )
            response_ts = response.get("ts")
            if (response.get("ok", True) is not True or not isinstance(response_ts, str)
                    or not _TS.fullmatch(response_ts)):
                raise ValueError("unconfirmed_response")
            ts = response_ts
        receipt.message_ts, receipt.sent_at = ts, timezone.now()
        receipt.status, receipt.error_code = Status.SENT, ""
    except SlackApiError as exc:
        if reconcile:
            receipt.error_code = "reconciliation_unavailable"
        else:
            _declined(receipt, exc, timezone.now())
    except Exception as exc:
        receipt.status = Status.UNCERTAIN
        receipt.error_code = "reconciliation_unconfirmed" if reconcile else type(exc).__name__[:80]
        receipt.next_attempt_at = timezone.now() + RECHECK_AFTER
    _save_outcome(receipt)


@transaction.atomic
def _prepare(req: Request) -> list[int]:
    current = Request.objects.select_for_update().get(pk=req.pk)
    if (current.work_period != req.work_period or current.sla_deadline != req.sla_deadline
            or current.status != RequestStatus.OPEN or current.sla_breach_notified_at
            or current.assignee_user_id != req.assignee_user_id):
        return []
    expected = destinations(current)
    if not expected:
        logger.warning("sla notification skipped: unconfirmed address request=%s period=%s", req.pk, req.work_period)
        return []
    ids = []
    for recipient, (channel, thread) in expected.items():
        receipt, _created = SLANotificationReceipt.objects.get_or_create(
            request=current, work_period=current.work_period, recipient=recipient,
            defaults={"deadline": current.sla_deadline, "channel_id": channel, "thread_ts": thread},
        )
        ids.append(receipt.pk)
    return ids


@transaction.atomic
def _complete(req: Request, now: datetime) -> bool:
    current = Request.objects.select_for_update().get(pk=req.pk)
    if (current.status != RequestStatus.OPEN or current.work_period != req.work_period
            or current.sla_deadline != req.sla_deadline or current.sla_breach_notified_at
            or current.sla_deadline is None):
        return False
    expected = destinations(current)
    receipts = SLANotificationReceipt.objects.filter(request=current, work_period=current.work_period)
    if not expected or any(not receipts.filter(
        recipient=recipient, status=Status.SENT, channel_id=channel, thread_ts=thread, deadline=current.sla_deadline,
    ).exists() for recipient, (channel, thread) in expected.items()):
        return False
    current.sla_breach_notified_at = now
    current.save(update_fields=["sla_breach_notified_at"])
    return True


def notify_overdue(client: WebClient, req: Request, now: datetime) -> bool:
    for receipt_id in _prepare(req):
        claim = _claim(receipt_id, timezone.now())
        if claim:
            _deliver(client, *claim, timezone.now())
    return _complete(req, now)


@transaction.atomic
def retry_declined_notification(receipt_id: int) -> bool:
    """After repairing Slack access, explicitly retry a definitive decline only.

    Unconfirmed sends require metadata reconciliation and cannot be reset here.
    The next tick still checks the stored destination, deadline and work period.
    """
    receipt = SLANotificationReceipt.objects.select_for_update().get(pk=receipt_id)
    if receipt.status != Status.FAILED:
        return False
    receipt.status, receipt.attempts = Status.PENDING, 0
    receipt.next_attempt_at = None
    receipt.save(update_fields=["status", "attempts", "next_attempt_at"])
    return True
