"""Send a public question or solution without repeating acknowledged content."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date

from django.utils.crypto import salted_hmac
from django.utils.translation import gettext as _
from slack_sdk.errors import SlackApiError, SlackClientError
from slack_sdk.web import WebClient

from bolt import constants as ids
from bolt.handlers import answer
from core.models import Request, ResolutionDelivery
from core.services import resolution as workflow
from core.services.mirror_files import collect_thread_image_files, upload_mirror_files
from core.services.ops_notify import notify_delivery_failure
from core.services.rich_text import rich_text_to_mrkdwn
from core.services.settings_resolver import get_trigger_prefix
from core.services.slack_delivery import definite_rejection, find_sent_message, single_attempt
from core.services.slack_profile import fetch_author_profile, format_laconic_user_message
from core.services.slack_text import escape_slack_text

logger = logging.getLogger("support_comms.resolution_delivery")


@dataclass(frozen=True)
class Draft:
    text: str
    anonymous: bool
    files: list[str]
    solution: bool


def draft(meta: dict, values: dict) -> Draft:
    final = meta["verb"] == "send"
    text_block, action = (
        (ids.ANSWER_TEXT_BLOCK, ids.ANSWER_TEXT_ACTION) if final else (ids.CLARIFY_TEXT_BLOCK, ids.CLARIFY_TEXT_ACTION)
    )
    field = values.get(text_block, {}).get(action, {})
    text = (rich_text_to_mrkdwn(field.get("rich_text_value")) or field.get("value") or "").strip()
    if not text:
        raise workflow.Conflict(_("Enter a message for the author."))
    if len(escape_slack_text(text)) > 35000:
        raise workflow.Conflict(_("Shorten the message before sending. Nothing has been sent."))
    anonymous = final and bool(
        values.get(ids.ANSWER_ANON_BLOCK, {}).get(ids.ANSWER_ANON_ACTION, {}).get("selected_options")
    )
    block, checkboxes = (
        (ids.ANSWER_FILES_BLOCK, ids.ANSWER_FILES_ACTION)
        if final else (ids.CLARIFY_FILES_BLOCK, ids.CLARIFY_FILES_ACTION)
    )
    options = values.get(block, {}).get(checkboxes, {}).get("selected_options") or []
    selected = list(dict.fromkeys(o.get("value") for o in options))
    if not set(selected).issubset(meta["files"]):
        raise workflow.Conflict(_("Choose images from the team thread."))
    return Draft(text, anonymous, selected, final)


def images(client: WebClient, req: Request, *, limit: int = 10) -> list[dict]:
    return collect_thread_image_files(
        client, channel_id=req.team_channel_id, thread_ts=req.internal_thread_ts,
        request_id=req.pk, refresh=True, limit=limit,
    )


def _metadata(receipt: ResolutionDelivery) -> dict:
    key = salted_hmac(
        "resolution-delivery", f"{receipt.request_id}:{receipt.work_period}:{receipt.pk}", algorithm="sha256",
    ).hexdigest()
    return {"event_type": "support_comms_delivery", "event_payload": {"key": key}}


def _pause(
    client: WebClient, req: Request, receipt: ResolutionDelivery, *, uncertain: bool, reason: str,
) -> None:
    claimed = ResolutionDelivery.objects.filter(pk=receipt.pk, claimed_at=receipt.claimed_at)
    if not uncertain and not receipt.message_ts:
        claimed.delete()
        message = _("Slack rejected the message. Reopen the form to send it again.")
    else:
        claimed.update(uncertain=uncertain, claimed_at=None)
        if not receipt.message_ts:
            message = _("Slack did not confirm delivery. Reopen the form to check without resending.")
        elif uncertain:
            message = _("File delivery is unconfirmed. Contact support before sending anything else.")
        else:
            message = _("The text was sent. Reopen the form to retry the missing attachments.")
    logger.warning(
        "delivery paused request=%s period=%s receipt=%s reason=%s uncertain=%s pending_files=%d",
        req.pk, req.work_period, receipt.pk, reason, uncertain, len(receipt.remaining_file_ids),
    )
    notify_delivery_failure(client, req, reason, kind="solution" if receipt.is_solution else "clarification")
    raise workflow.Conflict(message)


def _send_text(
    client: WebClient, req: Request, receipt: ResolutionDelivery, outgoing: Draft | None,
) -> None:
    try:
        if outgoing is None:
            ts = find_sent_message(
                client, req.source_channel_id, _metadata(receipt), thread_ts=req.source_root_ts, since=req.created_at,
            )
        else:
            actor = receipt.actor_user_id
            if outgoing.anonymous:
                text = escape_slack_text(outgoing.text)
            else:
                text = format_laconic_user_message(actor, fetch_author_profile(client, actor).name, outgoing.text)
            username = None
            if outgoing.anonymous:
                username = _("Team %(trigger)s") % {"trigger": get_trigger_prefix(req.team) + req.team.trigger}
            result = answer._post_source_answer(
                client, req, text, metadata=_metadata(receipt), anonymous_username=username,
            )
            ts = result.get("ts") or ""
            if not result.get("ok") or not re.fullmatch(r"\d{10}\.\d{6}", ts):
                raise ValueError("unconfirmed receipt")
    except (SlackClientError, OSError, ValueError) as exc:
        rejected = bool(outgoing and isinstance(exc, SlackApiError) and definite_rejection(exc))
        _pause(client, req, receipt, uncertain=not rejected, reason=type(exc).__name__)
        return
    workflow.confirm_text(req, receipt, ts)


def deliver(
    client: WebClient, req: Request, actor: str, outgoing: Draft | None,
    *, receipt_id: int | None, waiting_for: str, next_update: date | None,
) -> Request:
    if outgoing and outgoing.files:
        files = {f["id"]: f for f in images(client, req, limit=0)}
        if not set(outgoing.files).issubset(files):
            raise workflow.Conflict(_("An image is no longer available. Nothing has been sent."))
    else:
        files = {}
    if outgoing:
        receipt = workflow.reserve_send(
            req, actor, outgoing.files, solution=outgoing.solution, waiting_for=waiting_for, next_update=next_update,
        )
    elif receipt_id:
        receipt = workflow.resume_send(req, actor, receipt_id)
    else:
        raise workflow.Conflict(_("Reopen the form from the request card."))
    client = single_attempt(client)
    if not receipt.message_ts:
        _send_text(client, req, receipt, outgoing)
    if receipt.remaining_file_ids and not files:
        try:
            files = {f["id"]: f for f in images(client, req, limit=0)}
        except (SlackClientError, OSError) as exc:
            _pause(client, req, receipt, uncertain=False, reason=type(exc).__name__)
    for key in list(receipt.remaining_file_ids):
        if key not in files:
            _pause(client, req, receipt, uncertain=False, reason="file_unavailable")
        result = upload_mirror_files(
            client, channel_id=req.source_channel_id, thread_ts=req.source_root_ts,
            files=[files[key]], require_confirmation=True,
        )
        if key not in result.uploaded:
            _pause(client, req, receipt, uncertain=result.uncertain, reason="file_delivery_failed")
        receipt.remaining_file_ids.remove(key)
        if not ResolutionDelivery.objects.filter(pk=receipt.pk, claimed_at=receipt.claimed_at).update(
            remaining_file_ids=receipt.remaining_file_ids,
        ):
            raise workflow.Conflict(_("This card is out of date. Open the latest one."))
    return workflow.finish_send(req, receipt)
