"""Deliver replies from the request thread to the team thread."""

from __future__ import annotations

import logging
import time

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext as _
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from core.db_resilience import retriable_db
from core.models import (
    MirrorDirection,
    MirrorEvent,
    MirrorFilesStatus,
    MirrorTextStatus,
    Request,
    RequestStatus,
)
from core.services.idempotency import conditional_update
from core.services.resolution import Conflict, period_start, reply_time
from core.services.mirror_format import mirror_body_text
from core.services.mirror_files import (
    MIRROR_FILES_MAX_ATTEMPTS,
    file_ids_from_entries,
    upload_mirror_files,
)

logger = logging.getLogger("support_comms.mirror")

MIRROR_DELIVER_MAX_ATTEMPTS = 5
MIRROR_DELIVER_RETRY_DELAYS_SEC = (30, 60, 120, 300, 600)


def is_self_mirror(
    req: Request, *, src_channel_id: str = "", dst_channel_id: str = ""
) -> bool:
    """Fail closed for shared requests and their recorded delivery destination."""
    return (
        req.single_channel
        or bool(req.source_channel_id and req.source_channel_id == req.team_channel_id)
        or bool(src_channel_id and src_channel_id == dst_channel_id)
    )


def _outside_work_period(req: Request, ts: str) -> bool:
    if not req.resolution_workflow:
        return False
    if req.status != RequestStatus.OPEN:
        return True
    if req.work_period == 1:
        return False
    try:
        return reply_time(ts) < period_start(req)
    except Conflict:
        return True


def skip_unneeded_mirror_delivery(mev: MirrorEvent) -> bool:
    """Settle unsent phases without removing historical delivery receipts.

    Both the scheduler and the worker use this gate: old jobs and janitor
    reclaims must reach a terminal state instead of looping without a post.
    """
    if is_self_mirror(
        mev.request,
        src_channel_id=mev.src_channel_id,
        dst_channel_id=mev.dst_channel_id,
    ):
        reason = "same thread: no mirror needed"
    elif mev.direction == MirrorDirection.SOURCE_TO_INTERNAL and (
        not mev.request.internal_thread_ts or not mev.request.team_channel_id
        or mev.request.team_channel_id != mev.dst_channel_id
    ):
        reason = "unconfirmed destination: review request routes"
    elif (
        not mev.dst_ts
        and mev.text_status != MirrorTextStatus.OK
        and _outside_work_period(mev.request, mev.src_ts)
    ):
        # Acknowledged text still promises its attachments, even if resolution
        # happens between phases. Only a queued job with no deliveries is stopped.
        reason = "work period ended: unsent mirror canceled"
    else:
        return False
    MirrorEvent.objects.filter(
        pk=mev.pk, text_status__in=("", MirrorTextStatus.PENDING, MirrorTextStatus.SENDING)
    ).update(text_status=MirrorTextStatus.SKIPPED, text_error=reason)
    MirrorEvent.objects.filter(
        pk=mev.pk, files_status__in=("", MirrorFilesStatus.PENDING, MirrorFilesStatus.SENDING)
    ).update(files_status=MirrorFilesStatus.SKIPPED, files_error=reason)
    logger.info("mirror delivery skipped id=%s req=%s reason=%s", mev.id, mev.request_id, reason)
    return True


def fetch_canonical_message(
    client: WebClient, *, channel_id: str, thread_ts: str, message_ts: str
) -> dict | None:
    """Fetch the complete Slack message when the event contains only a partial copy."""
    if not callable(getattr(client, "conversations_replies", None)):
        return None
    try:
        resp = client.conversations_replies(
            channel=channel_id,
            ts=thread_ts,
            oldest=message_ts,
            inclusive=True,
            limit=200,
        )
        for msg in resp.get("messages") or []:
            if msg.get("ts") == message_ts:
                return msg
    except SlackApiError as exc:
        logger.warning(
            "mirror canonical fetch failed channel=%s ts=%s: %s",
            channel_id,
            message_ts,
            exc.response.get("error") if exc.response else exc,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "mirror canonical fetch error channel=%s ts=%s: %s",
            channel_id,
            message_ts,
            exc,
        )
    return None


@retriable_db(label="mirror_pipeline.reserve")
def _create_mirror_event_row(
    req: Request, *, src_ts: str, src_channel_id: str, dst_channel_id: str
) -> MirrorEvent:
    with transaction.atomic():
        return MirrorEvent.objects.create(
            request=req,
            direction=MirrorDirection.SOURCE_TO_INTERNAL,
            src_ts=src_ts,
            dst_ts="",
            src_channel_id=src_channel_id,
            dst_channel_id=dst_channel_id,
            text_status=MirrorTextStatus.PENDING,
            files_status=MirrorFilesStatus.PENDING,
        )


def _reserve_mirror_delivery(
    req: Request, *, src_ts: str, src_channel_id: str, dst_channel_id: str
) -> MirrorEvent | None:
    if _outside_work_period(req, src_ts):
        return None
    if is_self_mirror(req, src_channel_id=src_channel_id, dst_channel_id=dst_channel_id):
        return None
    try:
        return _create_mirror_event_row(
            req, src_ts=src_ts, src_channel_id=src_channel_id, dst_channel_id=dst_channel_id
        )
    except IntegrityError:
        logger.debug(
            "mirror reserve skipped request=%s src_ts=%s", req.id, src_ts
        )
        return None


def mirror_message_to_internal(
    req: Request, event: dict, client: WebClient
) -> None:
    src_ts = event.get("ts") or ""
    if not src_ts or not req.internal_thread_ts or not req.team_channel_id:
        return
    if _outside_work_period(req, src_ts):
        return
    if is_self_mirror(req):
        _touch_activity(req)
        return

    mev = _reserve_mirror_delivery(
        req,
        src_ts=src_ts,
        src_channel_id=req.source_channel_id,
        dst_channel_id=req.team_channel_id,
    )
    if mev is None:
        return

    expected = file_ids_from_entries(event.get("files") or [])
    logger.info(
        "mirror reserved id=%s req=%s src_ts=%s expected_file_ids=%s sync=%s",
        mev.id,
        req.id,
        src_ts,
        expected or "—",
        bool(getattr(settings, "MIRROR_DELIVER_SYNC", False)),
    )

    if getattr(settings, "MIRROR_DELIVER_SYNC", False):
        run_deliver_mirror(mev.id, client, event_fallback=event)
    else:
        schedule_deliver_mirror(mev.id, client=client)


def schedule_deliver_mirror(
    mirror_event_id: int, *, countdown: int = 0, client: WebClient | None = None
) -> None:
    try:
        mev = (
            MirrorEvent.objects.select_related("request__team")
            .filter(pk=mirror_event_id)
            .first()
        )
        if mev is None or skip_unneeded_mirror_delivery(mev):
            return
        if getattr(settings, "MIRROR_DELIVER_SYNC", False):
            from core.slack_client import slack_client

            run_deliver_mirror(mirror_event_id, client or slack_client)
            logger.info("mirror deliver sync rerun id=%s", mirror_event_id)
            return

        from core.tasks import deliver_mirror

        deliver_mirror.apply_async(args=(mirror_event_id,), countdown=countdown)
        logger.info(
            "mirror deliver scheduled id=%s in %ss", mirror_event_id, countdown
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "mirror deliver schedule failed id=%s: %s", mirror_event_id, exc
        )
        _notify_mirror_schedule_failure(mirror_event_id, str(exc), client=client)


def run_deliver_mirror(
    mirror_event_id: int,
    client: WebClient,
    *,
    event_fallback: dict | None = None,
) -> None:
    """Track text and file attempts separately so retries preserve successful deliveries."""
    _t0 = time.monotonic()
    mev = (
        MirrorEvent.objects.select_related("request", "request__team")
        .filter(pk=mirror_event_id)
        .first()
    )
    if mev is None:
        return
    if mev.direction != MirrorDirection.SOURCE_TO_INTERNAL:
        return
    if skip_unneeded_mirror_delivery(mev):
        return
    if mev.files_status == MirrorFilesStatus.FAILED:
        return
    # A failed text post must not strand files that can still be delivered.
    text_done = mev.text_status in (
        MirrorTextStatus.OK, MirrorTextStatus.FAILED, MirrorTextStatus.SKIPPED
    )
    files_done = mev.files_status in (
        MirrorFilesStatus.OK,
        MirrorFilesStatus.SKIPPED,
        "",
    )
    if text_done and files_done:
        return

    req = mev.request
    thread_ts = req.source_root_ts
    canonical = fetch_canonical_message(
        client,
        channel_id=mev.src_channel_id,
        thread_ts=thread_ts,
        message_ts=mev.src_ts,
    )
    if canonical is None and event_fallback and event_fallback.get("ts") == mev.src_ts:
        canonical = event_fallback
    if canonical is None:
        mev.text_attempts += 1
        mev.text_error = "canonical message not found"
        mev.save(update_fields=["text_attempts", "text_error"])
        _handle_delivery_failure(
            mev, client, phase="fetch", error="canonical message not found"
        )
        return

    user_id = canonical.get("user") or event_user_fallback(mev)
    text = (canonical.get("text") or "").strip()
    files = canonical.get("files") or []
    file_ids = file_ids_from_entries(files)
    _t_fetch = time.monotonic()
    logger.info(
        "mirror deliver start id=%s req=%s src_ts=%s attempt(text/files)=%s/%s "
        "text_status=%s files_status=%s file_ids=%s",
        mev.id,
        req.id,
        mev.src_ts,
        mev.text_attempts,
        mev.files_attempts,
        mev.text_status or "—",
        mev.files_status or "—",
        file_ids or "—",
    )

    if not mev.expected_file_ids and file_ids:
        mev.expected_file_ids = file_ids
    if not file_ids and mev.files_status == MirrorFilesStatus.PENDING:
        mev.files_status = MirrorFilesStatus.SKIPPED
    mev.save(update_fields=["expected_file_ids", "files_status"])

    delivery_error: str | None = None

    if mev.text_status == MirrorTextStatus.PENDING:
        # Claim the text before posting. Only the winner can call Slack.
        claim_now = timezone.now()
        claimed = conditional_update(
            MirrorEvent.objects.filter(
                pk=mev.id, text_status=MirrorTextStatus.PENDING
            ),
            text_status=MirrorTextStatus.SENDING,
            text_attempts=F("text_attempts") + 1,
            text_sending_at=claim_now,
        )
        if claimed != 1:
            return
        mev.text_status = MirrorTextStatus.SENDING
        mev.text_attempts += 1
        mev.text_sending_at = claim_now
        author_label = _resolve_author_label(client, user_id, req)
        try:
            resp = client.chat_postMessage(
                channel=mev.dst_channel_id,
                thread_ts=req.internal_thread_ts,
                text=mirror_body_text(
                    MirrorDirection.SOURCE_TO_INTERNAL,
                    text,
                    user_id,
                    files,
                    author_label=author_label,
                ),
                unfurl_links=False,
                unfurl_media=False,
            )
            mev.dst_ts = resp["ts"]
            mev.text_status = MirrorTextStatus.OK
            mev.text_error = ""
            mev.save(update_fields=["dst_ts", "text_status", "text_error"])
            _touch_activity(req)
        except SlackApiError as exc:
            err = exc.response.get("error") if exc.response else str(exc)
            delivery_error = f"text: {err}"
            mev.text_status = MirrorTextStatus.PENDING
            mev.text_error = delivery_error
            mev.save(update_fields=["text_status", "text_error"])

    if delivery_error:
        _handle_delivery_failure(mev, client, phase="text", error=delivery_error)
        return

    _t_text = time.monotonic()
    if not file_ids:
        if mev.files_status in ("", MirrorFilesStatus.PENDING):
            mev.files_status = MirrorFilesStatus.SKIPPED
            mev.save(update_fields=["files_status"])
        return

    if mev.files_status == MirrorFilesStatus.OK:
        return

    # Claim files separately so retrying an upload never posts the text a second time.
    files_claim_now = timezone.now()
    claimed = conditional_update(
        MirrorEvent.objects.filter(
            pk=mev.id, files_status__in=(MirrorFilesStatus.PENDING, "")
        ),
        files_status=MirrorFilesStatus.SENDING,
        files_attempts=F("files_attempts") + 1,
        files_sending_at=files_claim_now,
    )
    if claimed != 1:
        return
    mev.files_status = MirrorFilesStatus.SENDING
    mev.files_attempts += 1
    mev.files_sending_at = files_claim_now

    result = upload_mirror_files(
        client,
        channel_id=mev.dst_channel_id,
        thread_ts=req.internal_thread_ts,
        files=files,
        already_uploaded=mev.files_uploaded,
    )
    merged = list(dict.fromkeys([*mev.files_uploaded, *result.uploaded]))
    mev.files_uploaded = merged
    if result.file_message_ts:
        mev.file_dst_ts = list(
            dict.fromkeys([*(mev.file_dst_ts or []), *result.file_message_ts])
        )
    pending = [fid for fid in file_ids if fid not in merged]

    if not pending:
        mev.files_status = MirrorFilesStatus.OK
        mev.files_error = ""
        mev.save(
            update_fields=[
                "files_uploaded",
                "file_dst_ts",
                "files_attempts",
                "files_status",
                "files_error",
            ]
        )
        logger.info(
            "mirror files OK id=%s req=%s uploaded=%s file_dst_ts=%s "
            "timing(fetch/text/files)=%.2f/%.2f/%.2fs total=%.2fs",
            mev.id,
            req.id,
            merged,
            mev.file_dst_ts,
            _t_fetch - _t0,
            _t_text - _t_fetch,
            time.monotonic() - _t_text,
            time.monotonic() - _t0,
        )
        return

    mev.files_error = result.error or f"pending: {pending}"
    exhausted = mev.files_attempts >= MIRROR_FILES_MAX_ATTEMPTS
    hard_fail = result.permanent or exhausted

    if hard_fail:
        mev.files_status = MirrorFilesStatus.FAILED
        mev.save(
            update_fields=[
                "files_uploaded",
                "file_dst_ts",
                "files_attempts",
                "files_status",
                "files_error",
            ]
        )
        logger.error(
            "mirror files FAILED id=%s req=%s attempts=%s permanent=%s needed_scopes=%s error=%s",
            mev.id,
            req.id,
            mev.files_attempts,
            result.permanent,
            result.needed_scopes or "—",
            mev.files_error,
        )
        _post_files_fallback_note(client, req, files, pending)
        _notify_delivery_failure(client, mev, mev.files_error)
        return

    mev.files_status = MirrorFilesStatus.PENDING
    mev.save(
        update_fields=[
            "files_uploaded",
            "file_dst_ts",
            "files_attempts",
            "files_status",
            "files_error",
        ]
    )
    attempt_idx = min(mev.files_attempts, len(MIRROR_DELIVER_RETRY_DELAYS_SEC)) - 1
    logger.warning(
        "mirror files transient failure id=%s req=%s attempt=%s/%s error=%s — retry scheduled",
        mev.id,
        req.id,
        mev.files_attempts,
        MIRROR_FILES_MAX_ATTEMPTS,
        mev.files_error,
    )
    _notify_delivery_failure(client, mev, mev.files_error)
    schedule_deliver_mirror(
        mev.id,
        countdown=MIRROR_DELIVER_RETRY_DELAYS_SEC[max(0, attempt_idx)],
        client=client,
    )


def _handle_delivery_failure(
    mev: MirrorEvent, client: WebClient, *, phase: str, error: str
) -> None:
    exhausted = mev.text_attempts >= MIRROR_DELIVER_MAX_ATTEMPTS
    if exhausted:
        logger.error(
            "mirror %s FAILED id=%s req=%s attempts=%s/%s error=%s",
            phase, mev.id, mev.request_id, mev.text_attempts,
            MIRROR_DELIVER_MAX_ATTEMPTS, error,
        )
    else:
        logger.warning(
            "mirror %s transient failure id=%s req=%s attempt=%s/%s error=%s — retry scheduled",
            phase, mev.id, mev.request_id, mev.text_attempts,
            MIRROR_DELIVER_MAX_ATTEMPTS, error,
        )

    if phase == "text" and exhausted:
        mev.text_status = MirrorTextStatus.FAILED
        mev.save(update_fields=["text_status", "text_error", "text_attempts"])
        _notify_delivery_failure(client, mev, error)
        return
    if phase == "fetch" and exhausted:
        mev.text_status = MirrorTextStatus.FAILED
        mev.text_error = error
        mev.save(update_fields=["text_status", "text_error", "text_attempts"])
        _notify_delivery_failure(client, mev, error)
        return

    _notify_delivery_failure(client, mev, error)

    attempt_idx = min(mev.text_attempts, len(MIRROR_DELIVER_RETRY_DELAYS_SEC)) - 1
    schedule_deliver_mirror(
        mev.id,
        countdown=MIRROR_DELIVER_RETRY_DELAYS_SEC[max(0, attempt_idx)],
        client=client,
    )


def _notify_delivery_failure(client: WebClient, mev: MirrorEvent, error: str) -> None:
    from core.services.ops_notify import notify_mirror_failure

    mev = MirrorEvent.objects.select_related("request", "request__team").get(pk=mev.pk)
    notify_mirror_failure(client, mev, error)


def _notify_mirror_schedule_failure(
    mirror_event_id: int, error: str, *, client: WebClient | None = None
) -> None:
    from core.services.ops_notify import notify_mirror_schedule_failure
    from core.slack_client import slack_client

    notify_mirror_schedule_failure(client or slack_client, mirror_event_id, error)


def _resolve_author_label(client: WebClient, user_id: str, req: Request) -> str:
    if user_id and user_id == req.author_user_id and req.author_name:
        return req.author_name
    try:
        from core.services.slack_profile import fetch_author_profile

        name = fetch_author_profile(client, user_id).name
        return name if isinstance(name, str) else ""
    except Exception:  # noqa: BLE001
        from core.services.log_redact import pseudonymize

        logger.warning(
            "mirror author label resolve failed user=%s", pseudonymize(user_id), exc_info=True
        )
        return ""


def _post_files_fallback_note(
    client: WebClient, req: Request, files: list[dict], pending: list[str]
) -> None:
    """Offer links to the originals if a file transfer fails."""
    from core.services.slack_text import escape_slack_text

    links: list[str] = []
    pending_set = set(pending)
    for entry in files:
        if entry.get("id") not in pending_set:
            continue
        permalink = entry.get("permalink") or entry.get("url_private") or ""
        name = entry.get("name") or entry.get("title") or _("attachment")
        # Treat filenames as untrusted Slack markup.
        if permalink:
            links.append(f"• <{permalink}|{escape_slack_text(name)}>")
    if not links:
        return
    note = _(
        ":paperclip: _Failed to copy the attachment into this thread "
        "(see the ops alert). Original(s) in the source thread:_\n"
    ) + "\n".join(links)
    try:
        client.chat_postMessage(
            channel=req.team_channel_id,
            thread_ts=req.internal_thread_ts,
            text=note,
            unfurl_links=False,
            unfurl_media=False,
        )
        logger.info("mirror files fallback note posted req=%s links=%s", req.id, len(links))
    except SlackApiError as exc:
        logger.warning(
            "mirror files fallback note failed req=%s: %s",
            req.id,
            exc.response.get("error") if exc.response else exc,
        )


def event_user_fallback(mev: MirrorEvent) -> str:
    return mev.request.author_user_id or "unknown"


def _touch_activity(req: Request) -> None:
    req.last_activity_at = timezone.now()
    req.save(update_fields=["last_activity_at"])
