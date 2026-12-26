"""Keep the team card, notification text and reactions in sync."""

from __future__ import annotations

import logging

from django.utils.translation import gettext as _
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from core.models import Request, RequestStatus

logger = logging.getLogger("support_comms.card_status")

_STATUS_REACTIONS = frozenset({"eyes", "white_check_mark", "lock", "no_entry_sign"})


def status_badge(req: Request) -> str:
    if req.status == RequestStatus.OPEN:
        return _(":eyes: *In progress* — waiting for the team's answer in this thread.\n")
    if req.status == RequestStatus.ANSWERED:
        return _(":white_check_mark: *Answered* — can be replied to again or closed.\n")
    if req.status == RequestStatus.CLOSED:
        if req.answered_at:
            return _(":lock: *Closed* — thread finished, an answer was sent.\n")
        return _(
            ":no_entry_sign: *Closed without an answer* — thread finished, "
            "mirroring stopped.\n"
        )
    return ""


def card_fallback_text(req: Request) -> str:
    if req.cancellation_reason:
        return _("Request #%(id)s — cancelled") % {"id": req.id}
    if req.resolved_at:
        return _("Request #%(id)s — resolved") % {"id": req.id}
    if req.status == RequestStatus.OPEN:
        return _("Request #%(id)s — in progress") % {"id": req.id}
    if req.status == RequestStatus.ANSWERED:
        return _("Request #%(id)s — answered") % {"id": req.id}
    if req.answered_at:
        return _("Request #%(id)s — closed") % {"id": req.id}
    return _("Request #%(id)s — closed without an answer") % {"id": req.id}


def internal_card_reaction(req: Request) -> str | None:
    if req.resolved_at:
        return "white_check_mark"
    if req.cancellation_reason:
        return "no_entry_sign"
    if req.status == RequestStatus.OPEN:
        return "eyes"
    if req.status == RequestStatus.ANSWERED:
        return "white_check_mark"
    if req.status == RequestStatus.CLOSED:
        return "lock" if req.answered_at else "no_entry_sign"
    return None


def sync_internal_card_reactions(client: WebClient, req: Request) -> None:
    ts = req.internal_thread_ts
    if not ts:
        return
    channel = req.team_channel_id
    target = internal_card_reaction(req)

    for name in _STATUS_REACTIONS:
        if name == target:
            continue
        try:
            client.reactions_remove(channel=channel, name=name, timestamp=ts)
        except SlackApiError as exc:
            err = exc.response.get("error")
            if err not in ("no_reaction", "message_not_found"):
                logger.debug(
                    "reactions_remove %s for #%s: %s", name, req.id, err
                )

    if not target:
        return
    try:
        client.reactions_add(channel=channel, name=target, timestamp=ts)
    except SlackApiError as exc:
        err = exc.response.get("error")
        if err != "already_reacted":
            logger.debug(
                "reactions_add %s for #%s: %s", target, req.id, err
            )
