"""Dispatch eligible thread replies to the delivery pipeline."""

from __future__ import annotations

import logging

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from bolt.constants import REOPEN_REQUEST_BUTTON
from core.models import Request, RequestStatus
from core.services.i18n import activate_team_language
from core.services.idempotency import conditional_update
from core.services.mirror_format import build_mirror_text  # noqa: F401
from core.services.mirror_pipeline import (
    _touch_activity as touch_activity,
    mirror_message_to_internal,
)
from core.services.settings_resolver import get_trigger_prefix
from core.services import resolution
from core.services.trigger_parser import is_mirrorable_message

logger = logging.getLogger("support_comms.mirror")


def handle_possible_mirror(event: dict, client: WebClient) -> None:
    if not is_mirrorable_message(event):
        return

    channel_id = event.get("channel") or ""
    ts = event.get("ts") or ""
    thread_ts = event.get("thread_ts") or ""

    if not thread_ts or thread_ts == ts:
        return

    req = (
        Request.objects.select_related("team")
        .filter(
            status__in=[RequestStatus.OPEN, RequestStatus.ANSWERED],
        )
        .filter(_source_or_internal_q(channel_id=channel_id, thread_ts=thread_ts))
        .first()
    )
    if req is None:
        _notify_if_closed_thread(client, channel_id, thread_ts)
        return

    activate_team_language(req.team)

    if req.resolution_workflow and channel_id == req.source_channel_id and thread_ts == req.source_root_ts:
        try:
            changed = resolution.record_source_reply(req, event.get("user") or "", ts)
        except resolution.Conflict:
            return
        if changed:
            from bolt.handlers.resolution import refresh_cards

            req.refresh_from_db()
            refresh_cards(client, req)
        if req.single_channel:
            return

    # A shared thread already contains the original message. Copying it here creates a duplicate.
    if req.single_channel:
        touch_activity(req)
        return

    if channel_id == req.source_channel_id and thread_ts == req.source_root_ts:
        mirror_message_to_internal(req, event, client)


def _notify_if_closed_thread(
    client: WebClient, channel_id: str, thread_ts: str
) -> None:
    closed = (
        Request.objects.select_related("team")
        .filter(status=RequestStatus.CLOSED, resolution_workflow=False)
        .filter(_source_or_internal_q(channel_id=channel_id, thread_ts=thread_ts))
        .first()
    )
    if closed is None:
        return

    activate_team_language(closed.team)

    # Claim the notice first so concurrent replies produce just one hint per closure.
    claimed = conditional_update(
        Request.objects.filter(pk=closed.id, closed_notice_sent_at__isnull=True),
        closed_notice_sent_at=timezone.now(),
    )
    if claimed != 1:
        return

    prefix = get_trigger_prefix(closed.team)
    try:
        resp = client.chat_postMessage(
            channel=channel_id,
            thread_ts=thread_ts,
            unfurl_links=False,
            unfurl_media=False,
            text=_(
                "Request #%(id)s is closed. You can reopen it — "
                "or file a new one via `%(trigger)s`."
            )
            % {"id": closed.id, "trigger": f"{prefix}{closed.team.trigger}"},
            blocks=[
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": _(
                            "Request #%(id)s is closed. You can keep discussing in "
                            "the thread — the bot won't step in anymore. If you need "
                            "support, reopen the request."
                        )
                        % {"id": closed.id},
                    },
                },
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "style": "primary",
                            "text": {"type": "plain_text", "text": _("Reopen")},
                            "action_id": REOPEN_REQUEST_BUTTON,
                            "value": str(closed.id),
                        }
                    ],
                },
            ],
        )
    except SlackApiError as exc:
        logger.warning("closed-thread notice failed: %s", exc.response.get("error"))
        return

    notice_ts = resp.get("ts")
    Request.objects.filter(pk=closed.id).update(
        closed_notice_channel_id=channel_id,
        closed_notice_ts=notice_ts if isinstance(notice_ts, str) else "",
    )


def _source_or_internal_q(channel_id: str, thread_ts: str) -> Q:
    internal = Q(internal_channel_id=channel_id) | Q(internal_channel_id="", team__internal_channel_id=channel_id)
    return Q(source_channel_id=channel_id, source_root_ts=thread_ts) | (
        internal & Q(internal_thread_ts=thread_ts)
    )
