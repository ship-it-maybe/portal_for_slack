"""Periodic request maintenance, delivery retries and operational checks."""

from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.db.models import F, Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext as _
from core.slack_client import slack_client
from slack_sdk.errors import SlackApiError

from bolt.blocks import internal_post
from core.models import (
    MirrorDirection,
    MirrorEvent,
    MirrorFilesStatus,
    MirrorTextStatus,
    ProcessedEvent,
    Request,
    RequestEpisode,
    RequestHandover,
    RequestStatus,
    Team,
)
from core.services.i18n import bot_language
from core.services.idempotency import conditional_update
from core.services.internal_card_status import card_fallback_text, sync_internal_card_reactions
from core.services.request_episodes import end_open_episode
from core.services.settings_resolver import (
    get_auto_close_clarify_hours,
    get_auto_close_hours,
    get_retention_days,
)
from core.services.sla_format import build_sla_breach_author_message, format_urgency_label
from core.services.slack_profile import format_slack_user_profile_link
from core.services.working_hours import is_sla_breach_effective

logger = logging.getLogger("support_comms.tasks")

STUCK_MIRROR_RESERVATION_MINUTES = 5

# Scale the per-tick batch with the schedule to preserve throughput after an outage.
# A full batch can overlap the next tick.
SLA_TICK_BATCH = 2000


@shared_task
def sla_tick() -> None:
    """Notify the team and requester when a resolution deadline passes."""
    now = timezone.now()
    qs = Request.objects.filter(
        status=RequestStatus.OPEN,
        sla_deadline__lte=now,
        sla_breach_notified_at__isnull=True,
    ).exclude(resolution_workflow=True, internal_thread_ts="").select_related("team", "zone")

    scanned = notified = 0
    for req in qs[:SLA_TICK_BATCH]:
        scanned += 1
        if not is_sla_breach_effective(req.urgency, team=req.team, now=now):
            continue

        claimed = conditional_update(
            Request.objects.filter(
                pk=req.id, status=RequestStatus.OPEN, work_period=req.work_period,
                assignee_user_id=req.assignee_user_id,
                sla_deadline=req.sla_deadline, sla_breach_notified_at__isnull=True,
            ),
            sla_breach_notified_at=now,
        )
        if claimed != 1:
            continue
        notified += 1

        with bot_language(req.team):
            duty = (
                format_slack_user_profile_link(req.duty_user_id, req.duty_user_name)
                if req.duty_user_id
                else _("the team")
            )
            internal_text = _(":rotating_light: SLA #%(id)s (%(urgency)s). %(duty)s.") % {
                "id": req.id,
                "urgency": format_urgency_label(req.urgency),
                "duty": duty,
            }
            if req.resolution_workflow:
                duty = format_slack_user_profile_link(req.owner_id) if req.owner_id else _("the team")
                internal_text = _(":rotating_light: #%(id)s is past its resolution deadline. Assignee: %(owner)s.") % {
                    "id": req.pk, "owner": duty,
                }
            try:
                if req.internal_thread_ts:
                    slack_client.chat_postMessage(
                        channel=req.team_channel_id,
                        thread_ts=req.team_thread_ts if req.resolution_workflow else req.internal_thread_ts,
                        text=internal_text,
                        unfurl_links=False,
                        unfurl_media=False,
                    )
                else:
                    slack_client.chat_postMessage(
                        channel=req.team_channel_id,
                        text=internal_text,
                        unfurl_links=False,
                        unfurl_media=False,
                    )
            except SlackApiError as exc:
                logger.warning(
                    "sla internal notify failed for #%s: %s",
                    req.id,
                    exc.response.get("error"),
                )

            if not req.single_channel:
                try:
                    slack_client.chat_postMessage(
                        channel=req.source_channel_id,
                        thread_ts=req.source_root_ts,
                        text=(
                            _("The deadline for #%(id)s has passed. The team is still working on it.") % {"id": req.id}
                            if req.resolution_workflow else build_sla_breach_author_message(req.id)
                        ),
                        unfurl_links=False,
                        unfurl_media=False,
                    )
                except SlackApiError as exc:
                    logger.warning(
                        "sla author notify failed for #%s: %s",
                        req.id,
                        exc.response.get("error"),
                    )

    logger.info(
        "sla_tick: scanned=%s notified=%s capped=%s",
        scanned, notified, scanned >= SLA_TICK_BATCH,
    )


@shared_task
def auto_close_tick() -> None:
    """Use separate inactivity windows after an answer and a follow-up question."""
    now = timezone.now()
    _remind_idle_assignees()

    for team in Team.objects.all():
        answer_hours = get_auto_close_hours(team)
        clarify_hours = get_auto_close_clarify_hours(team)
        answer_threshold = now - timedelta(hours=answer_hours)
        clarify_threshold = now - timedelta(hours=clarify_hours)

        # The solution card (including the author's return action) stays in place.
        Request.objects.filter(
            team=team, resolution_workflow=True, status=RequestStatus.RESOLVED,
            resolved_at__lte=answer_threshold,
        ).update(status=RequestStatus.CLOSED, closed_at=now)
        base_qs = (
            Request.objects.filter(
                team=team,
                resolution_workflow=False,
                status__in=[RequestStatus.OPEN, RequestStatus.ANSWERED],
            )
            .select_related("team", "zone")
            .annotate(_activity=Coalesce(F("last_activity_at"), F("created_at")))
        )

        candidates: list[tuple[Request, int, str]] = []
        for annotated_req in base_qs.filter(
            Q(status=RequestStatus.ANSWERED) | Q(last_clarify_at__isnull=True),
            _activity__lte=answer_threshold,
        ).order_by("_activity")[:500]:
            candidates.append((annotated_req, answer_hours, "answer"))
        for annotated_req in base_qs.filter(
            status=RequestStatus.OPEN,
            last_clarify_at__isnull=False,
            _activity__lte=clarify_threshold,
        ).order_by("_activity")[:500]:
            candidates.append((annotated_req, clarify_hours, "clarify"))

        for req, hours, timer in candidates:
            closed_at = timezone.now()
            claimed = conditional_update(
                Request.objects.filter(
                    pk=req.id,
                    status=req.status, resolution_workflow=False,
                    last_activity_at=req.last_activity_at, last_clarify_at=req.last_clarify_at,
                ),
                status=RequestStatus.CLOSED,
                closed_at=closed_at,
            )
            if claimed != 1:
                continue
            req.status = RequestStatus.CLOSED
            req.closed_at = closed_at
            end_open_episode(req, "auto_closed")
            logger.info(
                "auto-close: closed #%s team=%s reason=%s_timer hours=%s "
                "last_activity=%s source=%s/%s internal_ts=%s",
                req.id, team.trigger,
                timer,
                hours,
                (req.last_activity_at or req.created_at).isoformat(),
                req.source_channel_id, req.source_root_ts,
                req.internal_thread_ts or "—",
            )
            with bot_language(team):
                if req.internal_thread_ts:
                    try:
                        slack_client.chat_update(
                            channel=team.internal_channel_id,
                            ts=req.internal_thread_ts,
                            blocks=internal_post.build(req),
                            text=card_fallback_text(req),
                        )
                    except SlackApiError as exc:
                        logger.warning(
                            "auto-close card update failed for #%s: %s",
                            req.id,
                            exc.response.get("error"),
                        )
                    sync_internal_card_reactions(slack_client, req)
                try:
                    slack_client.chat_postMessage(
                        channel=team.internal_channel_id,
                        thread_ts=req.internal_thread_ts or None,
                        text=_(":hourglass_flowing_sand: #%(id)s auto-closed (%(hours)sh without activity).")
                        % {"id": req.id, "hours": hours},
                        unfurl_links=False,
                        unfurl_media=False,
                    )
                except SlackApiError as exc:
                    logger.warning("auto-close notify failed: %s", exc.response.get("error"))


def _remind_idle_assignees() -> None:
    now = timezone.now()
    due = (
        Request.objects.filter(resolution_workflow=True, status=RequestStatus.OPEN)
        .exclude(internal_thread_ts="")
        .select_related("team")
        .annotate(_activity=Coalesce("last_activity_at", "created_at"))
        .filter(_activity__lte=now - timedelta(days=5))
        .filter(Q(idle_reminded_at__isnull=True) | Q(idle_reminded_at__lt=F("_activity")))
        .order_by("_activity")
    )
    for req in due[:500]:
        # Compare against the exact snapshot. A simultaneous message, handover or
        # reopen must not consume the next reminder or notify a former assignee.
        claimed = Request.objects.filter(
            pk=req.pk, status=RequestStatus.OPEN, work_period=req.work_period,
            last_activity_at=req.last_activity_at, idle_reminded_at=req.idle_reminded_at,
            assignee_user_id=req.assignee_user_id,
        ).update(idle_reminded_at=now)
        if not claimed:
            continue
        with bot_language(req.team):
            user = req.owner_id or req.team.admins.order_by("pk").values_list("slack_user_id", flat=True).first()
            text = _(
                "#%(id)s is still open. No updates for five days. Please post an update or record the solution."
            ) % {"id": req.pk}
            if not user or not user.isalnum() or not user.startswith(("U", "W")):
                from core.services.ops_notify import notify_delivery_failure

                logger.warning("idle reminder missing recipient request=%s", req.pk)
                notify_delivery_failure(slack_client, req, "missing_assignee", kind="idle_reminder")
                continue
            text = f"<@{user}> {text}"
            try:
                slack_client.chat_postMessage(
                    channel=req.team_channel_id, thread_ts=req.team_thread_ts or None,
                    text=text, unfurl_links=False, unfurl_media=False,
                )
            except SlackApiError as exc:
                logger.warning("idle reminder rejected request=%s error=%s", req.pk, exc.response.get("error"))
                Request.objects.filter(pk=req.pk, idle_reminded_at=now).update(idle_reminded_at=None)


@shared_task
def retention_tick() -> None:
    """Remove expired personal data and delivery records."""
    threshold = timezone.now() - timedelta(days=get_retention_days())

    old_closed = Request.objects.filter(
        status=RequestStatus.CLOSED,
        closed_at__lte=threshold,
    ).filter(~Q(question_text="") | ~Q(question_addition="") | ~Q(author_user_id=""))

    updated = old_closed.update(
        question_text="",
        question_addition="",
        requested_by_user_id="",
        assignee_user_id="",
        replacement_user_id="",
        resolved_by_user_id="",
        author_user_id="",
        author_name="",
        duty_user_id="",
        duty_user_name="",
        answered_by_user_id="",
    )
    logger.info("retention: PII cleared for %s requests", updated)

    # Clear actor IDs with request data while retaining anonymous timing history.
    RequestEpisode.objects.filter(
        request__status=RequestStatus.CLOSED,
        request__closed_at__lte=threshold,
    ).exclude(actor_user_id="", ended_by_user_id="").update(actor_user_id="", ended_by_user_id="")
    RequestHandover.objects.filter(
        request__status=RequestStatus.CLOSED, request__closed_at__lte=threshold,
    ).exclude(assignee_user_id="").update(assignee_user_id="", previous_user_id="")
    # Keep the minimum routing identity of unresolved requests, never old free text indefinitely.
    Request.objects.filter(
        resolution_workflow=True, status=RequestStatus.OPEN, created_at__lte=threshold,
    ).exclude(question_text="", question_addition="", requested_by_user_id="", author_name="").update(
        question_text="", question_addition="", requested_by_user_id="", author_name="", duty_user_name="",
    )

    RETENTION_DELETE_CHUNK_SIZE = 1000
    stale_qs = MirrorEvent.objects.filter(request__closed_at__lte=threshold)
    while True:
        chunk_ids = list(
            stale_qs.values_list("id", flat=True)[:RETENTION_DELETE_CHUNK_SIZE]
        )
        if not chunk_ids:
            break
        MirrorEvent.objects.filter(id__in=chunk_ids).delete()


@shared_task
def cleanup_processed_events() -> None:
    """Discard deduplication keys after the retry window."""
    threshold = timezone.now() - timedelta(hours=24)
    deleted, _ = ProcessedEvent.objects.filter(processed_at__lt=threshold).delete()
    logger.info("processed_events gc: %s rows", deleted)


@shared_task
def reclaim_mirror_reservations_tick() -> None:
    """Reclaim abandoned deliveries using the time each part was claimed."""
    from core.services.mirror_pipeline import schedule_deliver_mirror

    threshold = timezone.now() - timedelta(minutes=STUCK_MIRROR_RESERVATION_MINUTES)
    stuck = MirrorEvent.objects.filter(
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        dst_ts="",
        text_status=MirrorTextStatus.PENDING,
        text_attempts=0,
        created_at__lt=threshold,
    )[:200]

    reclaimed = 0
    with bot_language():
        for mev in stuck:
            schedule_deliver_mirror(mev.id)
            reclaimed += 1

        stuck_sending_text_ids = (
            MirrorEvent.objects.filter(
                direction=MirrorDirection.SOURCE_TO_INTERNAL,
                text_status=MirrorTextStatus.SENDING,
            )
            .annotate(_claimed_at=Coalesce(F("text_sending_at"), F("created_at")))
            .filter(_claimed_at__lt=threshold)
            .values_list("id", flat=True)[:200]
        )
        for mev_id in list(stuck_sending_text_ids):
            claimed = conditional_update(
                MirrorEvent.objects.filter(pk=mev_id, text_status=MirrorTextStatus.SENDING),
                text_status=MirrorTextStatus.PENDING,
            )
            if claimed:
                schedule_deliver_mirror(mev_id)
                reclaimed += 1

        stuck_sending_files_ids = (
            MirrorEvent.objects.filter(
                direction=MirrorDirection.SOURCE_TO_INTERNAL,
                files_status=MirrorFilesStatus.SENDING,
            )
            .annotate(_claimed_at=Coalesce(F("files_sending_at"), F("created_at")))
            .filter(_claimed_at__lt=threshold)
            .values_list("id", flat=True)[:200]
        )
        for mev_id in list(stuck_sending_files_ids):
            claimed = conditional_update(
                MirrorEvent.objects.filter(pk=mev_id, files_status=MirrorFilesStatus.SENDING),
                files_status=MirrorFilesStatus.PENDING,
            )
            if claimed:
                schedule_deliver_mirror(mev_id)
                reclaimed += 1

    if reclaimed:
        logger.warning(
            "reclaim_mirror_reservations: re-scheduled %s stuck reservation(s)",
            reclaimed,
        )


@shared_task
def refresh_resolution_cards_tick() -> None:
    """Repair committed status changes if Bolt stopped or Slack did not acknowledge an update."""
    from bolt.handlers.resolution import refresh_cards

    now = timezone.now()
    pending = Request.objects.filter(
        resolution_workflow=True, card_refresh_at__lte=now - timedelta(minutes=1),
    ).exclude(internal_thread_ts="").order_by("card_refresh_at")
    for req in pending.only("pk", "card_refresh_at")[:25]:
        # Leave a marker until success. A permanently missing card must not monopolize the batch.
        if Request.objects.filter(pk=req.pk, card_refresh_at=req.card_refresh_at).update(card_refresh_at=now):
            refresh_cards(slack_client, req)


@shared_task
def ops_health_tick() -> None:
    from core.services.ops_notify import run_health_notifications

    with bot_language():
        sent = run_health_notifications(slack_client)
    if sent:
        logger.info("ops_health_tick: sent %s alert(s)", sent)


def _mirror_event_team(mirror_event_id: int) -> Team | None:
    mev = (
        MirrorEvent.objects.filter(pk=mirror_event_id)
        .select_related("request__team")
        .first()
    )
    return mev.request.team if mev is not None else None


@shared_task
def deliver_mirror(mirror_event_id: int) -> None:
    """Deliver text and attachments from the original conversation to the team."""
    from core.services.mirror_pipeline import run_deliver_mirror

    team = _mirror_event_team(mirror_event_id)

    with bot_language(team):
        try:
            run_deliver_mirror(mirror_event_id, slack_client, event_fallback=None)
        except Exception as exc:
            from core.services.ops_notify import notify_mirror_unexpected_failure

            logger.exception(
                "deliver_mirror unexpected failure id=%s: %s", mirror_event_id, exc
            )
            notify_mirror_unexpected_failure(slack_client, mirror_event_id, str(exc))
            raise


@shared_task
def ops_weekly_digest_tick() -> None:
    from core.services.ops_notify import run_weekly_digest

    with bot_language():
        sent = run_weekly_digest(slack_client)
    if sent:
        logger.info("ops_weekly_digest_tick: digest sent")


@shared_task
def gcal_roster_sync_tick() -> None:
    """Once an hour, materialize Google Calendar events into the duty roster
    table (`DutyRosterEntry.source=gcal`). Best-effort per-team — one team's
    error (GCal down, bad credentials, etc.) shouldn't fail the whole tick
    and doesn't touch other teams' records (see
    core/services/duty/gcal_sync.py).
    """
    from core.services.duty.gcal_sync import sync_all_teams

    reports = sync_all_teams()
    for trigger, report in reports.items():
        if report.created or report.updated or report.deleted or report.errors:
            logger.info(
                "gcal_roster_sync_tick: team=%s created=%d updated=%d deleted=%d "
                "members_created=%d errors=%d outcome=%s",
                trigger, report.created, report.updated, report.deleted,
                report.members_created, len(report.errors), report.outcome,
            )
        for err in report.errors:
            logger.warning("gcal_roster_sync_tick: team=%s: %s", trigger, err)


@shared_task
def sheet_roster_sync_tick() -> None:
    """Once an hour, materialize a team's published Google Sheets CSV
    (`team.duty_sheet_url`) into the duty roster table
    (`DutyRosterEntry.source=sheet`). Best-effort per-team — like
    `gcal_roster_sync_tick` above, one team's error (network/broken link)
    doesn't fail the tick and doesn't touch other teams'/sources' records
    (see core/services/duty/sheet_sync.py).
    """
    from core.services.duty.sheet_sync import sync_all_teams as sync_all_teams_sheet

    reports = sync_all_teams_sheet()
    for trigger, report in reports.items():
        if report.created or report.updated or report.deleted or report.errors:
            logger.info(
                "sheet_roster_sync_tick: team=%s created=%d updated=%d deleted=%d "
                "members_created=%d errors=%d outcome=%s",
                trigger, report.created, report.updated, report.deleted,
                report.members_created, len(report.errors), report.outcome,
            )
        for err in report.errors:
            logger.warning("sheet_roster_sync_tick: team=%s: %s", trigger, err)


@shared_task
def heartbeat_tick() -> None:
    """Mark the WORKER as alive for the liveness probe.

    The task is executed by the worker itself, so its success proves more
    than `celery inspect ping`: the worker isn't just answering a control
    command, it's actually draining the queue. The probe reads the file's
    mtime with a cheap `find` instead of spinning up Python (see
    core/services/heartbeat.py).
    """
    from django.conf import settings

    from core.services.heartbeat import touch

    touch(settings.HEARTBEAT_WORKER_FILE)
