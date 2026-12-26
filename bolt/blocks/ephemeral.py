"""Build and update the messages that guide a requester through intake."""

from __future__ import annotations

import logging

from django.utils.translation import gettext as _
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from bolt.constants import CANCEL_REQUEST_BUTTON, CREATE_REQUEST_BUTTON
from core.models import Request
from core.services.payload import encode_payload
from core.services.settings_resolver import get_trigger_prefix
from core.services.sla_format import build_author_sla_lines

logger = logging.getLogger("support_comms.ephemeral")


def _p(prefix: str | None = None) -> str:
    return prefix or get_trigger_prefix()


def update_prompt_message(
    client: WebClient,
    channel: str,
    ts: str,
    *,
    text: str,
    blocks: list | None = None,
) -> bool:
    if not channel or not ts:
        return False
    try:
        client.chat_update(
            channel=channel,
            ts=ts,
            text=text,
            blocks=blocks if blocks is not None else [],
        )
    except SlackApiError as exc:
        logger.warning(
            "create-prompt update failed ch=%s ts=%s: %s",
            channel, ts, exc.response.get("error"),
        )
        return False
    return True


def delete_prompt_message(client: WebClient, channel: str, ts: str) -> bool:
    """Return whether Slack accepted the deletion."""
    if not channel or not ts:
        return False
    try:
        client.chat_delete(channel=channel, ts=ts)
    except SlackApiError as exc:
        if exc.response.get("error") == "message_not_found":
            return True
        logger.warning(
            "create-prompt delete failed ch=%s ts=%s: %s",
            channel, ts, exc.response.get("error"),
        )
        return False
    return True


def cleanup_shared_prompt(client: WebClient, req: Request) -> bool:
    if not req.source_status_ts:
        return True
    if not req.single_channel or req.source_status_ts in (req.source_root_ts, req.internal_thread_ts):
        return False
    return delete_prompt_message(client, req.source_channel_id, req.source_status_ts)


def build_create_prompt_text(team_trigger: str, prefix: str | None = None) -> str:
    return _("Create a request for %(trigger)s?") % {
        "trigger": f"{_p(prefix)}{team_trigger}"
    }


def build_resolution_prompt_text(payload: dict) -> str:
    link = f"https://slack.com/archives/{payload['channel']}/p{payload['thread_ts'].replace('.', '')}"
    return (
        _("Continue with <%(link)s|this question>? No request has been created yet.")
        if payload.get("has_question")
        else _("Write a question for the team. No request has been created yet.")
    ) % {"link": link}


def build_create_prompt(team_trigger: str, payload: dict, prefix: str | None = None) -> list[dict]:
    token = encode_payload(payload)
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    build_resolution_prompt_text(payload)
                    if payload.get("resolution_workflow")
                    else build_create_prompt_text(team_trigger, prefix)
                ),
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "style": "primary",
                    "text": {
                        "type": "plain_text",
                        "text": (
                            _("Continue with this question")
                            if payload.get("resolution_workflow") and payload.get("has_question")
                            else _("Write a question")
                            if payload.get("resolution_workflow")
                            else _("Create request")
                        ),
                    },
                    "action_id": CREATE_REQUEST_BUTTON,
                    "value": token,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": _("Not needed")},
                    "action_id": CANCEL_REQUEST_BUTTON,
                    "value": token,
                },
            ],
        },
    ]


def build_request_created(req: Request, prefix: str | None = None) -> tuple[str, list[dict]]:
    p = _p(prefix)
    sla_lines = build_author_sla_lines(req.urgency, req.sla_deadline, team=req.team)
    sla_block = "\n".join(sla_lines) if sla_lines else ""
    text = _(
        ":white_check_mark: *Request #%(id)s* is with team `%(team)s`."
    ) % {"id": req.id, "team": f"{p}{req.team.trigger}"}
    if sla_block:
        text += f"\n{sla_block}"
    blocks = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": text},
        },
    ]
    return text, blocks


def build_unknown_trigger(trigger: str, prefix: str | None = None) -> str:
    return _(
        ":warning: Trigger `%(trigger)s` is not linked to any team. "
        "Ask your administrator to add it in Django Admin (the «Teams» section)."
    ) % {"trigger": f"{_p(prefix)}{trigger}"}


def build_disabled_trigger(trigger: str, prefix: str | None = None) -> str:
    return _(
        ":pause_button: Team `%(trigger)s` is temporarily disabled. "
        "Try later or contact your administrator."
    ) % {"trigger": f"{_p(prefix)}{trigger}"}


def build_rate_limited() -> str:
    return _(
        ":no_entry_sign: You are calling the bot too often. "
        "Please wait a minute and try again."
    )


def build_bare_mention_hint() -> str:
    return _(
        ":information_source: Add the team trigger word after mentioning the bot, "
        "for example: `@bot helpdesk my question`."
    )


def build_already_exists(source_channel_id: str, source_thread_ts: str, req: Request | None = None) -> str:
    """Link to the thread the requester can read."""
    ts_anchor = source_thread_ts.replace(".", "")
    link = f"https://slack.com/archives/{source_channel_id}/p{ts_anchor}?thread_ts={source_thread_ts}"
    if req is not None and req.resolution_workflow:
        from core.services.internal_card_status import card_fallback_text

        if not req.internal_thread_ts:
            return _(
                "Request #%(id)s: delivery could not be confirmed. Contact the team; do not submit again."
            ) % {"id": req.id}
        status_ts = req.internal_thread_ts if req.single_channel else req.source_status_ts
        if status_ts:
            link = (f"https://slack.com/archives/{source_channel_id}/p{status_ts.replace('.', '')}"
                    f"?thread_ts={source_thread_ts}")
        return _("%(status)s. <%(link)s|View request and available actions>") % {
            "status": card_fallback_text(req),
            "link": link,
        }
    return _(":information_source: This thread already has an active request. <%(link)s|Go to the discussion>") % {
        "link": link
    }
