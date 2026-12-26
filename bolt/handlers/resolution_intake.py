"""Short-lived intake context, kept out of Slack metadata limits."""

from __future__ import annotations

import logging
from uuid import uuid4

from django.core.cache import cache
from django.db import DatabaseError
from django.utils import timezone
from django.utils.crypto import salted_hmac
from slack_sdk.errors import SlackApiError, SlackRequestError
from slack_sdk.web import WebClient

from core.models import Request, Team
from core.services.trigger_parser import parse_mention, parse_trigger_any

logger = logging.getLogger("support_comms.resolution_intake")


def delivery_metadata(req: Request) -> dict:
    key = salted_hmac("resolution-intake-card", f"{req.pk}:{req.team_id}", algorithm="sha256").hexdigest()
    return {"event_type": "support_comms_request", "event_payload": {"request_key": key, "team_id": str(req.team_id)}}


def reconcile(client: WebClient, req: Request) -> bool:
    """Bind only one exact card from this authenticated bot; never resend."""
    from bolt.handlers.create_request import _finalize_prompt, _notify_author_failure
    from core.models import Request
    from core.services.ops_notify import notify_delivery_failure

    if req.internal_thread_ts:
        return True
    payload = {
        "channel": req.source_channel_id,
        "thread_ts": req.source_root_ts,
        "prompt_ts": req.source_status_ts,
        "author": req.author_user_id,
        "requested_by": req.requested_by_user_id,
        "resolution_workflow": True,
    }
    try:
        from core.services.slack_delivery import find_sent_message

        ts = find_sent_message(
            client,
            req.team_channel_id,
            delivery_metadata(req),
            thread_ts=req.source_root_ts if req.single_channel else "",
            since=req.created_at,
        )
        marker = timezone.now()
        claimed = Request.objects.filter(pk=req.pk, internal_thread_ts="").update(
            internal_thread_ts=ts, card_refresh_at=marker,
        )
        req.refresh_from_db()
        if claimed and req.card_refresh_at == marker:
            _finalize_prompt(client, payload, req, req.team)
        return bool(req.internal_thread_ts)
    except (SlackApiError, SlackRequestError, TimeoutError, OSError, ValueError, DatabaseError) as exc:
        notify_delivery_failure(client, req, type(exc).__name__, kind="reconcile_initial_card")
        from django.utils.translation import gettext as _

        _notify_author_failure(
            client,
            payload,
            _("We could not safely confirm request #%(id)s. Contact the team with this number; do not submit again.")
            % {"id": req.id},
        )
        return False


def remember(data: dict, reference: str = "") -> str:
    reference = reference or uuid4().hex
    cache.set(f"resolution-intake:{reference}", data, timeout=86400)
    return reference


def recall(payload: dict) -> dict:
    try:
        data = cache.get(f"resolution-intake:{payload.get('intake_ref', '')}")
    except Exception:
        logger.warning("intake draft cache unavailable")
        return {}
    return data if isinstance(data, dict) else {}


def open_draft(payload: dict, caller: str) -> dict:
    """Each caller keeps a private draft even when the invitation is shared."""
    source_ref = payload.get("source_ref") or payload.get("intake_ref") or uuid4().hex
    index = f"resolution-intake-owner:{source_ref}:{caller}"
    try:
        draft_ref = cache.get(index)
        draft = recall({"intake_ref": draft_ref}) if isinstance(draft_ref, str) else {}
        if not draft or draft.get("draft_owner") != caller:
            draft = {**recall({"intake_ref": source_ref}), "addition": "", "draft_owner": caller}
            draft_ref = remember(draft)
            cache.set(index, draft_ref, timeout=86400)
        return {**payload, "source_ref": source_ref, "intake_ref": draft_ref, "requested_by": caller}
    except Exception:
        logger.warning("private intake draft unavailable; explicit question required")
        return {**payload, "source_ref": source_ref, "intake_ref": "", "requested_by": caller}


def is_public_source(client: WebClient, channel: str) -> bool:
    try:
        info: dict = client.conversations_info(channel=channel).get("channel", {})
        return isinstance(info, dict) and info.get("is_private") is False
    except (SlackApiError, SlackRequestError, TimeoutError, OSError):
        return False


def prepare(client: WebClient, team: Team, event: dict, *, fetch_root: bool = False) -> dict:
    """Only a verified human root can supply another person's question."""
    root_ts = event.get("thread_ts") or event["ts"]
    root = event if root_ts == event["ts"] and not fetch_root else {}
    if not root:
        try:
            messages: list[dict] = client.conversations_replies(
                channel=event["channel"],
                ts=root_ts,
                limit=1,
                inclusive=True,
            ).get("messages", [])
            root = messages[0] if isinstance(messages, list) and messages and messages[0].get("ts") == root_ts else {}
        except (SlackApiError, SlackRequestError, TimeoutError, OSError):
            root = {}
    valid_author = root.get("user") if not root.get("bot_id") and root.get("subtype", "") in ("", "file_share") else ""
    if not isinstance(valid_author, str):
        valid_author = ""
    text = root.get("text", "") if valid_author else ""
    parsed = parse_trigger_any(text, [team.trigger_prefix] if team.trigger_prefix else [])
    if parsed is None:
        from core.services.settings_resolver import get_trigger_prefix

        parsed = parse_trigger_any(text, [get_trigger_prefix(team)]) or parse_mention(text)
    has_question = bool((parsed.tail if parsed and parsed.at_start else text).strip())
    share = event["channel"] == team.internal_channel_id
    if not share:
        share = is_public_source(client, event["channel"])
    data = {
        "question": text if has_question and share else "",
        "addition": "",
        "author": valid_author or event["user"],
        "share_source_context": share,
    }
    try:
        reference = remember(data)
    except Exception:
        logger.warning("intake source cache unavailable; explicit question required")
        reference = ""
    return {
        "resolution_workflow": True,
        "intake_ref": reference,
        "has_question": bool(reference and data["question"]),
        "destination": team.internal_channel_id,
        "tail": "",
    }
