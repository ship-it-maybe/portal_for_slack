"""State transitions for requests tracked to a confirmed solution.

Slack calls happen outside transactions. Every mutation rechecks the current period,
assignee and delivery reservation under the same row lock.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from core.models import Request, RequestEpisode, RequestEpisodeKind, RequestHandover, RequestStatus, ResolutionDelivery
from core.services.thread_routing import ThreadInUse, other_route_message, reserve_reopen
from core.services.working_hours import compute_sla_deadline


class Conflict(Exception):
    """The user can see the reason, so never include internal data or external errors."""


def period_start(req: Request) -> datetime:
    if req.work_period == 1:
        return req.created_at
    return req.episodes.get(seq=req.work_period).started_at


def reply_time(ts: str) -> datetime:
    try:
        return datetime.fromtimestamp(float(ts), tz=UTC)
    except (OverflowError, OSError, TypeError, ValueError) as exc:
        raise Conflict(_("Choose a message from the current discussion.")) from exc


def _locked(req: Request) -> Request:
    current = Request.objects.select_for_update().filter(
        pk=req.pk, resolution_workflow=True, work_period=req.work_period,
    ).first()
    if not current:
        raise Conflict(_("This card is out of date. Open the latest one."))
    return current


def _save_card(req: Request, fields: list[str]) -> None:
    # Persist the refresh with the transition. A worker can finish a lost chat.update after a crash.
    req.card_refresh_at = timezone.now()
    req.save(update_fields=[*fields, "card_refresh_at"])


def finish_card_refresh(req: Request, ok: bool) -> None:
    if ok and Request.objects.filter(pk=req.pk, card_refresh_at=req.card_refresh_at).update(
        card_refresh_at=None, **({"source_status_ts": ""} if req.single_channel else {}),
    ):
        return
    # A newer render can finish and clear its marker before a stale Slack update lands.
    Request.objects.filter(pk=req.pk, card_refresh_at=None).update(card_refresh_at=timezone.now())


def _require_open(current: Request, actor: str, *, delivering: bool = False) -> None:
    if current.status != RequestStatus.OPEN or not actor or actor != current.owner_id:
        raise Conflict(_("Only the current assignee can do this on an open request."))
    if not delivering and ResolutionDelivery.objects.filter(request=current).exists():
        raise Conflict(_("Delivery is pending. Check the original thread before continuing."))


def _first_reply(req: Request, actor: str, sent_at: datetime) -> None:
    if not req.answered_at or sent_at < req.answered_at:
        req.answered_at = sent_at
        req.answered_by_user_id = actor
        req.first_response_seconds = max(0, int((sent_at - period_start(req)).total_seconds()))


@transaction.atomic
def record_source_reply(req: Request, user: str, ts: str) -> bool:
    """Only a public reply counts. Return True if the visible waiting state changed."""
    current = _locked(req)
    if current.status != RequestStatus.OPEN or not user:
        return False
    sent_at = reply_time(ts)
    if sent_at < period_start(current) or sent_at > timezone.now():
        return False
    if user == current.owner_id:
        _first_reply(current, user, sent_at)
    resume = (
        current.waiting_for == "author" and user == current.author_user_id
        and (not current.last_clarify_at or sent_at >= current.last_clarify_at)
    )
    if resume:
        current.card_refresh_at = timezone.now()
        current.waiting_for = ""
        current.next_update_on = None
        current.last_clarify_at = None
    current.last_activity_at = max(sent_at, current.last_activity_at or current.created_at)
    current.save(update_fields=[
        "answered_at", "answered_by_user_id", "first_response_seconds", "last_activity_at",
        "waiting_for", "last_clarify_at", "next_update_on", "card_refresh_at",
    ])
    return resume


def may_accept(req: Request, actor: str) -> bool:
    if not actor:
        return False
    if req.owner_id:
        return actor == req.replacement_user_id
    return (
        req.team.admins.filter(slack_user_id=actor).exists()
        or req.team.duty_members.filter(is_active=True, slack_user_id=actor).exists()
    )


@transaction.atomic
def accept(req: Request, actor: str) -> Request:
    current = _locked(req)
    if current.status != RequestStatus.OPEN or not may_accept(current, actor):
        raise Conflict(_("Only the proposed replacement or a coordinator of an unassigned request can accept it."))
    if ResolutionDelivery.objects.filter(request=current).exists():
        raise Conflict(_("Delivery is pending. Check the original thread before continuing."))
    RequestHandover.objects.create(
        request=current, work_period=current.work_period,
        previous_user_id=current.owner_id, assignee_user_id=actor,
    )
    current.assignee_user_id = actor
    current.replacement_user_id = ""
    current.last_activity_at = timezone.now()
    _save_card(current, ["assignee_user_id", "replacement_user_id", "last_activity_at"])
    return current


@transaction.atomic
def offer(req: Request, actor: str, replacement: str) -> Request:
    current = _locked(req)
    _require_open(current, actor)
    if replacement and replacement == current.replacement_user_id:
        raise Conflict(_("This colleague has already been asked to take over."))
    if not replacement or replacement == actor:
        raise Conflict(_("Choose another team member."))
    current.replacement_user_id = replacement
    _save_card(current, ["replacement_user_id"])
    return current


def _set_progress(req: Request, waiting_for: str, next_update: date | None, now: datetime) -> None:
    if waiting_for not in ("author", "partner", ""):
        raise Conflict(_("Choose a valid status."))
    req.waiting_for = waiting_for
    req.next_update_on = next_update
    req.last_clarify_at = now if waiting_for == "author" else None
    req.last_activity_at = now


@transaction.atomic
def progress(req: Request, actor: str, waiting_for: str, next_update: date | None) -> Request:
    current = _locked(req)
    _require_open(current, actor)
    _set_progress(current, waiting_for, next_update, timezone.now())
    _save_card(current, ["waiting_for", "next_update_on", "last_clarify_at", "last_activity_at"])
    return current


def _end(req: Request, actor: str, reason: str, now: datetime) -> Request:
    # Older creation code can have missed its best-effort initial history row.
    episode, _created = RequestEpisode.objects.get_or_create(
        request=req, seq=req.work_period,
        defaults={"kind": RequestEpisodeKind.INITIAL, "started_at": req.created_at, "sla_deadline": req.sla_deadline},
    )
    if episode.ended_at:
        raise Conflict(_("This work period has already ended."))
    episode.end_reason = reason
    episode.ended_at = now
    episode.ended_by_user_id = actor
    episode.first_response_at = req.answered_at
    episode.resolution_ts = req.resolution_ts
    episode.breach_notified_at = req.sla_breach_notified_at
    episode.save(update_fields=[
        "end_reason", "ended_at", "ended_by_user_id", "first_response_at", "resolution_ts", "breach_notified_at",
    ])
    req.replacement_user_id = ""
    _set_progress(req, "", None, now)
    _save_card(req, [
        "status", "closed_at", "cancellation_reason", "resolved_at", "resolved_by_user_id", "resolution_ts",
        "replacement_user_id", "waiting_for", "next_update_on", "last_activity_at", "last_clarify_at",
        "answered_at", "answered_by_user_id", "first_response_seconds",
    ])
    return req


@transaction.atomic
def cancel(req: Request, actor: str, reason: str) -> Request:
    current = _locked(req)
    _require_open(current, actor)
    if reason not in ("duplicate", "withdrawn"):
        raise Conflict(_("Choose why the request is being cancelled."))
    current.status = RequestStatus.CLOSED
    current.closed_at = timezone.now()
    current.cancellation_reason = reason
    return _end(current, actor, reason, current.closed_at)


def _resolve(current: Request, actor: str, ts: str, speaker: str) -> Request:
    now = timezone.now()
    if speaker == current.owner_id:
        _first_reply(current, speaker, min(reply_time(ts), now))
    current.status = RequestStatus.RESOLVED
    current.resolved_at = now
    current.resolved_by_user_id = actor
    current.resolution_ts = ts
    return _end(current, actor, "resolved", now)


@transaction.atomic
def link_solution(req: Request, actor: str, ts: str, speaker: str) -> Request:
    current = _locked(req)
    _require_open(current, actor)
    if not speaker or reply_time(ts) < period_start(current):
        raise Conflict(_("Choose a message from the current discussion."))
    return _resolve(current, actor, ts, speaker)


@transaction.atomic
def reopen(req: Request, actor: str) -> Request:
    current = _locked(req)
    if (
        not actor or current.author_user_id != actor or not current.resolved_at
        or current.status not in (RequestStatus.RESOLVED, RequestStatus.CLOSED)
    ):
        raise Conflict(_("Only the author can return a resolved request to work."))
    now = timezone.now()
    try:
        deadline = compute_sla_deadline(current.urgency, team=current.team, now=now)
    except (ValueError, RuntimeError) as exc:
        raise Conflict(_("Could not calculate the new deadline. Check the team's working hours.")) from exc
    current.work_period += 1
    current.status = RequestStatus.OPEN
    current.sla_deadline = deadline
    current.last_activity_at = now
    current.resolved_at = current.closed_at = current.answered_at = None
    current.sla_breach_notified_at = current.idle_reminded_at = None
    current.first_response_seconds = None
    current.resolution_ts = current.resolved_by_user_id = current.answered_by_user_id = ""
    try:
        with transaction.atomic():
            reserve_reopen(current)
            _save_card(current, [
                "work_period", "status", "sla_deadline", "last_activity_at", "resolved_at", "closed_at",
                "answered_at", "sla_breach_notified_at", "idle_reminded_at", "first_response_seconds",
                "resolution_ts", "resolved_by_user_id", "answered_by_user_id",
            ])
    except (IntegrityError, ThreadInUse) as exc:
        raise Conflict(other_route_message()) from exc
    RequestEpisode.objects.create(
        request=current, seq=current.work_period, kind=RequestEpisodeKind.REOPEN,
        started_at=now, sla_deadline=deadline, actor_user_id=actor,
    )
    return current


@transaction.atomic
def reserve_send(
    req: Request, actor: str, file_ids: list[str], *, solution: bool,
    waiting_for: str, next_update: date | None,
) -> ResolutionDelivery:
    current = _locked(req)
    _require_open(current, actor)
    if current.single_channel or current.source_channel_id == current.team_channel_id or not current.source_status_ts:
        raise Conflict(_("Open the current request card in its original channel."))
    if waiting_for not in ("", "author", "partner"):
        raise Conflict(_("Choose a valid status."))
    return ResolutionDelivery.objects.create(
        request=current, work_period=current.work_period, actor_user_id=actor,
        is_solution=solution, waiting_for=waiting_for, next_update_on=next_update,
        remaining_file_ids=file_ids, claimed_at=timezone.now(),
    )


@transaction.atomic
def resume_send(req: Request, actor: str, receipt_id: int) -> ResolutionDelivery:
    current = _locked(req)
    _require_open(current, actor, delivering=True)
    receipt = ResolutionDelivery.objects.select_for_update().filter(
        request=current, pk=receipt_id, actor_user_id=actor, work_period=current.work_period,
    ).first()
    if not receipt:
        raise Conflict(_("This card is out of date. Open the latest one."))
    if receipt.claimed_at:
        if receipt.claimed_at > timezone.now() - timedelta(minutes=10):
            raise Conflict(_("This message is already being sent."))
        # The worker may have died between a Slack call and writing its receipt.
        receipt.uncertain = not receipt.message_ts or bool(receipt.remaining_file_ids)
    if receipt.uncertain and receipt.message_ts and receipt.remaining_file_ids:
        raise Conflict(_("File delivery is unconfirmed. Contact support before sending anything else."))
    receipt.claimed_at = timezone.now()
    receipt.save(update_fields=["claimed_at", "uncertain"])
    return receipt


@transaction.atomic
def confirm_text(req: Request, receipt: ResolutionDelivery, ts: str) -> None:
    current = _locked(req)
    _require_open(current, receipt.actor_user_id, delivering=True)
    sent_at = min(reply_time(ts), timezone.now())
    if sent_at < period_start(current) or not ResolutionDelivery.objects.filter(
        request=current, pk=receipt.pk, claimed_at=receipt.claimed_at, message_ts="",
    ).update(message_ts=ts, uncertain=False):
        raise Conflict(_("Could not verify that reply. Check the thread and try again."))
    receipt.message_ts = ts
    receipt.uncertain = False
    _first_reply(current, receipt.actor_user_id, sent_at)
    if not receipt.is_solution and sent_at >= (current.last_activity_at or current.created_at):
        _set_progress(current, receipt.waiting_for, receipt.next_update_on, sent_at)
    else:
        current.last_activity_at = max(current.last_activity_at or current.created_at, sent_at)
    _save_card(current, [
        "answered_at", "answered_by_user_id", "first_response_seconds", "last_activity_at",
        "waiting_for", "last_clarify_at", "next_update_on",
    ])


@transaction.atomic
def finish_send(req: Request, receipt: ResolutionDelivery) -> Request:
    current = _locked(req)
    _require_open(current, receipt.actor_user_id, delivering=True)
    complete = ResolutionDelivery.objects.filter(
        request=current, pk=receipt.pk, claimed_at=receipt.claimed_at, work_period=current.work_period,
        uncertain=False, remaining_file_ids=[], message_ts=receipt.message_ts,
    )
    if not receipt.message_ts or not complete.delete()[0]:
        raise Conflict(_("Delivery is pending. Check the original thread before continuing."))
    if receipt.is_solution:
        return _resolve(current, receipt.actor_user_id, receipt.message_ts, receipt.actor_user_id)
    return current
