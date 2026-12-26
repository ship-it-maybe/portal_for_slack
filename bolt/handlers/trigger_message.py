"""Handle explicit commands and app mentions in a source channel."""

from __future__ import annotations

import logging

from django.db.models import Q
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from bolt.blocks import ephemeral
from core.models import ProcessedEvent, Request, RequestStatus, Team
from core.services.i18n import activate_team_language
from core.services.idempotency import make_event_key, mark_processed
from core.services.payload import encode_payload
from core.services.rate_limit import default as default_rate_limiter
from core.services.settings_resolver import (
    get_candidate_prefixes,
    get_downtime_message,
    get_downtime_mode,
    get_rate_limit,
    get_trigger_prefix,
)
from core.services.trigger_parser import (
    ParsedTrigger,
    is_processable_message,
    parse_mention,
    parse_trigger_any,
)

logger = logging.getLogger("support_comms.trigger")

# The signed state must fit both buttons and view metadata. The button has the tighter limit.
_TOKEN_BUDGET = 1900


def _cap_tail(payload: dict, *, budget: int = _TOKEN_BUDGET) -> dict:
    """Trim the question to fit the signed payload budget."""
    if len(encode_payload(payload)) <= budget:
        return payload
    tail = payload.get("tail") or ""
    lo, hi = 0, len(tail)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(encode_payload({**payload, "tail": tail[:mid]})) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return {**payload, "tail": tail[:lo]}


def handle_message(event: dict, client: WebClient) -> bool:
    if not is_processable_message(event):
        logger.info("Trigger skipped reason=message_filtered")
        return False

    text = event.get("text") or ""
    parsed = parse_trigger_any(text, get_candidate_prefixes())
    if not parsed:
        logger.info("Trigger skipped reason=no_matching_trigger")
        return False

    return _run_flow(event, parsed, client)


def handle_mention(event: dict, client: WebClient) -> None:
    text = event.get("text") or ""
    parsed = parse_mention(text)
    if not parsed:
        channel_id = event.get("channel") or ""
        user_id = event.get("user") or ""
        _post_ephemeral(
            client,
            channel_id,
            user_id,
            _ephemeral_thread_ts(event),
            ephemeral.build_bare_mention_hint(),
        )
        return

    _run_flow(event, parsed, client)


def _ephemeral_thread_ts(event: dict) -> str | None:
    """Keep validation hints in the thread where the command was typed."""
    return event.get("thread_ts") or None


def _run_flow(event: dict, parsed: ParsedTrigger, client: WebClient) -> bool:
    channel_id = event.get("channel") or ""
    ts = event.get("ts") or ""

    # Keep a deduplication claim only if the user saw a result.
    event_key = make_event_key(channel_id, ts, kind="trigger")
    try:
        return _serve_trigger(event, parsed, client, event_key)
    except Exception:
        ProcessedEvent.objects.filter(event_key=event_key).delete()
        raise


def _serve_trigger(event: dict, parsed: ParsedTrigger, client: WebClient, event_key: str) -> bool:
    channel_id = event.get("channel") or ""
    ts = event.get("ts") or ""
    user_id = event.get("user") or ""
    root_ts = event.get("thread_ts") or ts
    ephemeral_ts = _ephemeral_thread_ts(event)

    # Only the worker that claimed the event can post the prompt.
    if not mark_processed(event_key):
        _log_no_flow(f"duplicate event ts={ts}", channel_id, user_id, parsed.trigger)
        return True

    try:
        team = Team.objects.get(trigger=parsed.trigger)
    except Team.DoesNotExist:
        # Treat unknown words in the middle of a sentence as prose so replies still reach the team.
        if not parsed.at_start:
            _log_no_flow(
                "unknown trigger mid-text (prose, not served)",
                channel_id,
                user_id,
                parsed.trigger,
            )
            ProcessedEvent.objects.filter(event_key=event_key).delete()
            return False
        _log_no_flow("unknown trigger", channel_id, user_id, parsed.trigger)
        _post_ephemeral(
            client,
            channel_id,
            user_id,
            ephemeral_ts,
            ephemeral.build_unknown_trigger(parsed.trigger, prefix=parsed.prefix or None),
        )
        return True

    activate_team_language(team)

    # Resolve the team first, then check its configured prefix.
    if parsed.prefix and parsed.prefix != get_trigger_prefix(team):
        _log_no_flow(
            f"prefix mismatch (got {parsed.prefix!r}, expected {get_trigger_prefix(team)!r})",
            channel_id,
            user_id,
            parsed.trigger,
        )
        return True

    if not team.is_active:
        _log_no_flow("team inactive", channel_id, user_id, parsed.trigger)
        _post_ephemeral(
            client,
            channel_id,
            user_id,
            ephemeral_ts,
            ephemeral.build_disabled_trigger(parsed.trigger, prefix=get_trigger_prefix(team)),
        )
        return True

    if not default_rate_limiter().allow(f"user:{user_id}", per_minute=get_rate_limit(team)):
        _log_no_flow(f"rate limit ({get_rate_limit(team)}/min)", channel_id, user_id, parsed.trigger)
        _post_ephemeral(client, channel_id, user_id, ephemeral_ts, ephemeral.build_rate_limited())
        return True

    # Throttle before sending even a maintenance notice to Slack.
    if get_downtime_mode():
        _log_no_flow("downtime mode", channel_id, user_id, parsed.trigger)
        _post_ephemeral(client, channel_id, user_id, ephemeral_ts, get_downtime_message())
        return True

    requests = Request.objects.filter(
        team=team,
        source_channel_id=channel_id,
        source_root_ts=root_ts,
    )
    requests = requests.filter(
        Q(resolution_workflow=True) | Q(status__in=[RequestStatus.OPEN, RequestStatus.ANSWERED])
    )
    active = requests.order_by("-created_at").first()
    if active and (active.internal_thread_ts or active.resolution_workflow):
        if active.resolution_workflow and not active.internal_thread_ts:
            from bolt.handlers.resolution_intake import reconcile
            if not reconcile(client, active):
                return True
        _log_no_flow(
            f"active request #{active.id} already in thread",
            channel_id,
            user_id,
            parsed.trigger,
        )
        _post_ephemeral(
            client,
            channel_id,
            user_id,
            ephemeral_ts,
            ephemeral.build_already_exists(channel_id, root_ts, req=active),
        )
        return True

    payload = _cap_tail(
        {
            "team_id": team.id,
            "channel": channel_id,
            "thread_ts": root_ts,
            "invocation_ts": ts,
            "author": user_id,
            "tail": parsed.tail,
        }
    )
    if team.resolution_workflow:
        from bolt.handlers.resolution_intake import prepare

        payload.update(prepare(client, team, event))
    prefix = get_trigger_prefix(team)
    blocks = ephemeral.build_create_prompt(team.trigger, payload, prefix=prefix)
    prompt_ts = _post_create_prompt(
        client,
        channel_id,
        root_ts,
        text=(
            ephemeral.build_resolution_prompt_text(payload)
            if team.resolution_workflow
            else ephemeral.build_create_prompt_text(team.trigger, prefix)
        ),
        blocks=blocks,
    )
    if prompt_ts:
        from core.services.log_redact import pseudonymize

        logger.info(
            "create-prompt message sent ch=%s ts=%s user=%s trigger=%s root_ts=%s",
            channel_id,
            prompt_ts,
            pseudonymize(user_id),
            team.trigger,
            root_ts,
        )
    else:
        ProcessedEvent.objects.filter(event_key=event_key).delete()
    return True


def _log_no_flow(reason: str, channel_id: str, user_id: str, trigger: str) -> None:
    logger.info(
        "trigger not served: reason=%s ch=%s user=%s trigger=%s",
        reason, channel_id, user_id, trigger,
    )


def _post_create_prompt(
    client: WebClient,
    channel: str,
    thread_ts: str,
    *,
    text: str,
    blocks: list,
) -> str:
    """Use a regular thread reply so subsequent steps can update it in place."""
    try:
        resp = client.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=text,
            blocks=blocks,
            unfurl_links=False,
            unfurl_media=False,
        )
    except SlackApiError as exc:
        logger.warning(
            "create-prompt post failed ch=%s root_ts=%s: %s", channel, thread_ts, exc.response.get("error")
        )
        return ""
    return resp.get("ts") or ""


def _post_ephemeral(
    client: WebClient,
    channel: str,
    user: str,
    thread_ts: str | None,
    text: str = "",
    blocks: list | None = None,
) -> bool:
    kwargs: dict = {
        "channel": channel,
        "user": user,
        "text": text or " ",
        "blocks": blocks,
    }
    if thread_ts:
        kwargs["thread_ts"] = thread_ts
    try:
        client.chat_postEphemeral(**kwargs)
        return True
    except SlackApiError as exc:
        logger.warning("ephemeral failed ch=%s user=%s: %s", channel, user, exc.response.get("error"))
        return False
