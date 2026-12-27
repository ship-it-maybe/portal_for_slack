"""Reflect edits and deletions in the linked conversation."""

from __future__ import annotations

import logging

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from bolt.blocks import internal_post
from bolt.handlers import mirror, trigger_message
from core.models import MirrorEvent, Request, RequestStatus
from core.services.thread_routing import AmbiguousThread, active_routes, one_route
from core.services.i18n import activate_team_language
from core.services.internal_card_status import card_fallback_text
from core.services.idempotency import make_event_key, mark_processed
from core.services.mirror_pipeline import (
    _touch_activity,
    is_self_mirror,
    mirror_message_to_internal,
    schedule_deliver_mirror,
    skip_unneeded_mirror_delivery,
)
from core.services.settings_resolver import get_candidate_prefixes
from core.services.trigger_parser import parse_trigger_any

logger = logging.getLogger("support_comms.edits")


def _question_text_from_message(text: str) -> str:
    parsed = parse_trigger_any(text, get_candidate_prefixes())
    body = parsed.tail.strip() if parsed else text.strip()
    return body or _("(no description — see the source thread)")


def _update_request_card_from_root_edit(
    req: Request, new_text: str, client: WebClient
) -> None:
    if req.resolution_workflow:
        from bolt.handlers.resolution import refresh_cards
        from bolt.handlers.resolution_intake import is_public_source

        if not req.single_channel and not is_public_source(client, req.source_channel_id):
            return
        req.question_text = _question_text_from_message(new_text)
        req.card_refresh_at = timezone.now()
        req.save(update_fields=["question_text", "card_refresh_at"])
        refresh_cards(client, req)
        return
    req.question_text = _question_text_from_message(new_text)
    req.save(update_fields=["question_text"])
    try:
        client.chat_update(
            channel=req.team_channel_id,
            ts=req.internal_thread_ts,
            blocks=internal_post.build(req),
            text=card_fallback_text(req),
        )
    except SlackApiError as exc:
        logger.warning("internal card chat_update failed: %s", exc.response.get("error"))


def handle_message_changed(event: dict, client: WebClient) -> None:
    channel_id = event.get("channel") or ""
    message = event.get("message") or {}
    new_ts = message.get("ts") or ""
    new_text = message.get("text") or ""
    editor = message.get("user") or ""
    if not channel_id or not new_ts:
        return

    previous = event.get("previous_message") or {}
    prev_text = previous.get("text") or ""
    changed_by_person = not message.get("bot_id") and (
        new_text != prev_text or message.get("files") or previous.get("files")
    )
    thread_ts = message.get("thread_ts") or new_ts
    req = None
    if changed_by_person:
        try:
            req = one_route(active_routes(channel_id, thread_ts).select_related("team", "zone"))
        except AmbiguousThread:
            return
        if req and (channel_id, thread_ts) != (req.source_channel_id, req.source_root_ts):
            req = None
    if req and req.team_channel_id and req.internal_thread_ts:
        activate_team_language(req.team)
        question_timestamps: tuple[str, ...] = (req.source_root_ts,)
        if not req.resolution_workflow:
            question_timestamps += (req.source_invocation_ts,)
        if new_ts in question_timestamps:
            if req.resolution_workflow and not req.share_source_context:
                return
            _update_request_card_from_root_edit(req, new_text, client)
            _touch_activity(req)
            return
        if is_self_mirror(req):
            for shared_event in MirrorEvent.objects.filter(
                request=req, src_channel_id=channel_id, src_ts=new_ts
            ):
                skip_unneeded_mirror_delivery(shared_event)
            _touch_activity(req)
            return

    mevs = list(
        MirrorEvent.objects.select_related("request__team")
        .filter(src_channel_id=channel_id, src_ts=new_ts)
        .exclude(dst_ts="")
    )
    if mevs:
        activate_team_language(mevs[0].request.team)
        for mev in mevs:
            if mev.request.resolution_workflow and mev.request.status not in (
                RequestStatus.OPEN, RequestStatus.ANSWERED
            ):
                continue
            if skip_unneeded_mirror_delivery(mev):
                if changed_by_person:
                    _touch_activity(mev.request)
                continue
            try:
                client.chat_update(
                    channel=mev.dst_channel_id,
                    ts=mev.dst_ts,
                    text=mirror.build_mirror_text(mev.direction, new_text, editor),
                )
            except SlackApiError as exc:
                logger.warning("mirror chat_update failed: %s", exc.response.get("error"))
        return

    if changed_by_person:
        if req and req.team_channel_id and req.internal_thread_ts:
            activate_team_language(req.team)
            pending = MirrorEvent.objects.filter(
                request=req,
                src_channel_id=channel_id,
                src_ts=new_ts,
                dst_ts="",
            ).first()
            synthetic = {
                "channel": channel_id,
                "ts": new_ts,
                "user": editor,
                "text": new_text,
                "thread_ts": thread_ts,
            }
            if message.get("files"):
                synthetic["files"] = message["files"]
            if pending:
                schedule_deliver_mirror(pending.id)
            else:
                mirror_message_to_internal(req, synthetic, client)
            return

    prefixes = get_candidate_prefixes()
    if parse_trigger_any(new_text, prefixes) is None:
        return
    if parse_trigger_any(previous.get("text") or "", prefixes) is not None:
        return

    if not mark_processed(make_event_key(channel_id, new_ts, kind="trigger-edit")):
        return

    synthetic = {
        "channel": channel_id,
        "channel_type": event.get("channel_type", "channel"),
        "ts": new_ts,
        "user": editor,
        "text": new_text,
    }
    thread_ts = message.get("thread_ts")
    if thread_ts:
        synthetic["thread_ts"] = thread_ts
    trigger_message.handle_message(synthetic, client)


def handle_message_deleted(event: dict, client: WebClient) -> None:
    channel_id = event.get("channel") or ""
    deleted_ts = event.get("deleted_ts") or ""
    if not channel_id or not deleted_ts:
        return

    for mev in MirrorEvent.objects.filter(
        src_channel_id=channel_id, src_ts=deleted_ts
    ):
        if mev.dst_ts:
            try:
                client.chat_delete(channel=mev.dst_channel_id, ts=mev.dst_ts)
            except SlackApiError as exc:
                logger.warning("mirror chat_delete failed: %s", exc.response.get("error"))
        for file_ts in mev.file_dst_ts or []:
            try:
                client.chat_delete(channel=mev.dst_channel_id, ts=file_ts)
            except SlackApiError as exc:
                logger.warning(
                    "mirror file chat_delete failed: %s", exc.response.get("error")
                )
        mev.delete()

    try:
        req = one_route(
            Request.objects.select_related("team")
            .filter(source_channel_id=channel_id, status__in=[RequestStatus.OPEN, RequestStatus.ANSWERED])
            .filter(Q(source_root_ts=deleted_ts) | Q(source_invocation_ts=deleted_ts))
        )
    except AmbiguousThread:
        return
    if req and req.team_channel_id and req.internal_thread_ts:
        activate_team_language(req.team)
        try:
            client.chat_postMessage(
                channel=req.team_channel_id,
                thread_ts=req.internal_thread_ts,
                text=_("The source message was deleted by the author."),
                unfurl_links=False,
                unfurl_media=False,
            )
        except SlackApiError as exc:
            logger.warning("delete notice failed: %s", exc.response.get("error"))
