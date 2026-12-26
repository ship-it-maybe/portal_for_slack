"""Slack interactions for explicit solutions, substitutions and author returns."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date

from slack_bolt import Ack
from slack_sdk.errors import SlackClientError
from slack_sdk.web import WebClient
from django.utils import timezone
from django.utils.translation import gettext as _

from bolt.blocks import ephemeral, internal_post
from bolt.blocks import resolution as forms
from bolt.handlers import answer, resolution_delivery
from core.models import Request, RequestStatus, ResolutionDelivery
from core.services import resolution as workflow
from core.services.i18n import activate_team_language, bot_language
from core.services.idempotency import mark_processed
from core.services.internal_card_status import card_fallback_text, sync_internal_card_reactions
from core.services.mirror_pipeline import fetch_canonical_message
from core.services.ops_notify import notify_delivery_failure
from core.services.payload import PayloadError, decode_payload

logger = logging.getLogger("support_comms.resolution")


def _member(client: WebClient, req: Request, user: str) -> bool:
    """No stale membership fallback for granting ownership or releasing a solution."""
    if not re.fullmatch(r"[UW][A-Z0-9]{1,31}", user):
        return False
    cursor = ""
    try:
        for _page in range(50):
            result = client.conversations_members(channel=req.team_channel_id, limit=200, cursor=cursor or None)
            if user in (result.get("members") or []):
                return True
            cursor = (result.get("response_metadata") or {}).get("next_cursor") or ""
            if not cursor:
                break
    except (SlackClientError, OSError) as exc:
        logger.warning("membership lookup failed request=%s kind=%s", req.pk, type(exc).__name__)
    return False


def refresh_cards(client: WebClient, req: Request) -> None:
    """Retry only updates of identified bot cards. A retry always renders the latest state."""
    current = Request.objects.select_related("team", "zone", "intake_path").filter(
        pk=req.pk, resolution_workflow=True,
    ).first()
    if not current or not current.internal_thread_ts:
        return
    with bot_language(current.team):
        ok = _update_cards(client, current)
    workflow.finish_card_refresh(current, ok)


def _update_cards(client: WebClient, req: Request) -> bool:
    updates: list[tuple[str, str, Callable[[Request], list[dict]]]] = [
        (req.team_channel_id, req.internal_thread_ts, internal_post.build),
    ]
    if not req.single_channel:
        updates.append((req.source_channel_id, req.source_status_ts, internal_post.build_source_status))
    ok = True
    if req.single_channel and req.source_status_ts:
        try:
            ok = ephemeral.cleanup_shared_prompt(client, req)
        except (SlackClientError, OSError) as exc:
            logger.warning("prompt cleanup failed request=%s kind=%s", req.pk, type(exc).__name__)
            ok = False
    for channel, ts, render in updates:
        if not ts:
            ok = False
            continue
        try:
            client.chat_update(channel=channel, ts=ts, blocks=render(req), text=card_fallback_text(req))
        except (SlackClientError, OSError) as exc:
            ok = False
            logger.warning("card refresh failed request=%s channel=%s kind=%s", req.pk, channel, type(exc).__name__)
            notify_delivery_failure(client, req, "status_update_failed", kind="status")
    try:
        sync_internal_card_reactions(client, req)
    except (SlackClientError, OSError) as exc:
        logger.warning("card reaction failed request=%s kind=%s", req.pk, type(exc).__name__)
    return ok


def _request(pk: int, period: int) -> Request:
    req = Request.objects.select_related("team", "zone", "intake_path").filter(
        pk=pk, resolution_workflow=True, work_period=period,
    ).first()
    if not req or not req.internal_thread_ts:
        raise workflow.Conflict(_("This card is out of date. Open the latest one."))
    activate_team_language(req.team)
    return req


def _eligible(message: dict, req: Request, start: float) -> bool:
    ts = message.get("ts") or ""
    return bool(
        message.get("thread_ts") == req.source_root_ts and ts != req.source_root_ts
        and re.fullmatch(r"\d+\.\d{6}", ts) and start <= float(ts) <= timezone.now().timestamp()
        and message.get("user") and not message.get("bot_id")
        and message.get("subtype") in (None, "file_share", "thread_broadcast")
        and (message.get("text") or message.get("files"))
    )


def _replies(client: WebClient, req: Request) -> list[dict]:
    start = workflow.period_start(req).timestamp()
    cursor = ""
    replies: list[dict] = []
    for _page in range(10):
        data = client.conversations_replies(
            channel=req.source_channel_id, ts=req.source_root_ts, oldest=f"{start:.6f}",
            limit=100, cursor=cursor or None,
        )
        replies.extend(m for m in data.get("messages") or [] if _eligible(m, req, start))
        cursor = (data.get("response_metadata") or {}).get("next_cursor") or ""
        if not cursor:
            break
    return replies


def _open(client: WebClient, req: Request, actor: str, verb: str, trigger: str) -> None:
    if not actor or actor != req.owner_id or req.status != RequestStatus.OPEN:
        raise workflow.Conflict(_("Only the current assignee can do this on an open request."))
    reads_thread = (verb == "link" and req.single_channel) or (
        verb in ("send", "progress") and not req.single_channel
    )
    if reads_thread:
        # Use the short-lived trigger before checking membership and reading a long thread.
        response = client.views_open(trigger_id=trigger, view=forms.loading())
        if not _member(client, req, actor):
            message = _("Could not verify team membership. Please try again.")
            client.views_update(
                view_id=response["view"]["id"], view={**forms.loading(), "blocks": [forms.note(message)]},
            )
            return
    if verb in ("send", "progress") and not req.single_channel:
        receipt = ResolutionDelivery.objects.filter(request=req, work_period=req.work_period).first()
        files = []
        if not receipt:
            try:
                files = resolution_delivery.images(client, req)
            except (SlackClientError, OSError) as exc:
                logger.warning("attachment list failed request=%s kind=%s", req.pk, type(exc).__name__)
        view = forms.form(req, actor, "retry" if receipt else verb, files=files, receipt=receipt)
        client.views_update(view_id=response["view"]["id"], view=view)
    elif verb == "link" and req.single_channel:
        try:
            replies = _replies(client, req)
        except (SlackClientError, OSError) as exc:
            logger.warning("reply list failed request=%s kind=%s", req.pk, type(exc).__name__)
            replies = []
        client.views_update(
            view_id=response["view"]["id"], view=forms.form(req, actor, verb, replies=replies),
        )
    elif verb in ("link", "handover", "cancel", "wait"):
        client.views_open(trigger_id=trigger, view=forms.form(req, actor, verb))
    else:
        raise workflow.Conflict(_("This card is out of date. Open the latest one."))


def _notify(client: WebClient, req: Request, actor: str, *, returned: bool) -> None:
    if not re.fullmatch(r"[UW][A-Z0-9]{1,31}", actor):
        return
    text = (
        _("<@%(user)s>, the author returned #%(id)s to work.")
        if returned else _("<@%(user)s>, please accept #%(id)s on the request card.")
    ) % {"id": req.pk, "user": actor}
    try:
        client.chat_postMessage(
            channel=req.team_channel_id, thread_ts=req.team_thread_ts,
            text=text, unfurl_links=False, unfurl_media=False,
        )
    except (SlackClientError, OSError) as exc:
        logger.warning("handover notification failed request=%s kind=%s", req.pk, type(exc).__name__)
        notify_delivery_failure(client, req, "assignment_notice_failed", kind="status")


def handle_action(ack: Ack, body: dict, client: WebClient) -> None:
    ack()
    action = body["actions"][0]
    value = (action.get("selected_option") or action).get("value") or ""
    match = re.fullmatch(r"([a-z]+):(\d{1,18}):(\d{1,9})", value)
    if not match:
        return
    verb, pk, period = match.groups()
    actor = body["user"]["id"]
    container = body.get("container") or {}
    channel = container.get("channel_id") or (body.get("channel") or {}).get("id")
    ts = answer._body_message_ts(body)
    if not channel or not ts:
        return
    try:
        req = _request(int(pk), int(period))
        expected = (req.team_channel_id, req.internal_thread_ts)
        if verb == "return" and not req.single_channel:
            expected = (req.source_channel_id, req.source_status_ts)
        if (channel, ts) != expected:
            raise workflow.Conflict(_("Open the current request card in its original channel."))
        if verb == "return":
            req = workflow.reopen(req, actor)
            refresh_cards(client, req)
            _notify(client, req, req.owner_id, returned=True)
        elif verb == "accept":
            if not workflow.may_accept(req, actor) or not _member(client, req, actor):
                raise workflow.Conflict(_("You cannot accept this request. Check the proposed assignee."))
            refresh_cards(client, workflow.accept(req, actor))
        else:
            _open(client, req, actor, verb, body["trigger_id"])
    except workflow.Conflict as exc:
        answer._ephemeral(client, channel, actor, str(exc), container.get("thread_ts"))
    except (SlackClientError, OSError) as exc:
        logger.warning("action failed request=%s kind=%s", pk, type(exc).__name__)
        answer._ephemeral(client, channel, actor, _("Could not open the form. Please try again."))


def _value(values: dict, key: str) -> str:
    return str(((values.get(key) or {}).get("choice", {}).get("selected_option") or {}).get("value") or "")


def _link(client: WebClient, req: Request, actor: str, values: dict) -> Request:
    field = values.get("solution", {})
    ts = (field.get("message", {}).get("selected_option") or {}).get("value") or ""
    if not ts:
        url = field.get("link", {}).get("value") or ""
        match = re.fullmatch(
            r"https://(?:[\w-]+\.)?slack\.com/archives/([A-Z0-9]+)/p(\d{10})(\d{6})(?:\?.*)?", url,
        )
        if not match or match[1] != req.source_channel_id:
            raise workflow.Conflict(_("Use a Slack link to a reply in the original thread."))
        ts = f"{match[2]}.{match[3]}"
    if not re.fullmatch(r"\d{10}\.\d{6}", ts):
        raise workflow.Conflict(_("Choose a message from the current discussion."))
    message = fetch_canonical_message(
        client, channel_id=req.source_channel_id, thread_ts=req.source_root_ts, message_ts=ts,
    )
    if (
        not message or not _eligible(message, req, workflow.period_start(req).timestamp())
        or (not req.single_channel and message.get("user") != actor)
    ):
        raise workflow.Conflict(_("Could not verify that reply. Check the thread and try again."))
    return workflow.link_solution(req, actor, ts, message["user"])


def _waiting(values: dict) -> tuple[str, date | None]:
    waiting = _value(values, "waiting") or "working"
    when = values.get("next", {}).get("date", {}).get("selected_date")
    return ("" if waiting == "working" else waiting), date.fromisoformat(when) if when else None


def handle_submit(ack: Ack, body: dict, view: dict, client: WebClient) -> None:
    actor = body["user"]["id"]
    values = view.get("state", {}).get("values", {})
    field = next(iter(values), "solution")
    try:
        meta = decode_payload(view.get("private_metadata") or "")
        verb = meta["verb"]
        req = _request(meta["request"], meta["period"])
        if (
            actor != meta["actor"] or actor != req.owner_id or req.status != RequestStatus.OPEN
            or req.team_channel_id != meta["channel"] or req.internal_thread_ts != meta["card"]
        ):
            raise workflow.Conflict(_("This card is out of date. Open the latest one."))
        waiting, when = _waiting(values)
        draft = resolution_delivery.draft(meta, values) if verb in ("send", "progress") else None
        if verb == "cancel" and _value(values, "reason") not in ("duplicate", "withdrawn"):
            raise workflow.Conflict(_("Choose why the request is being cancelled."))
    except (PayloadError, KeyError, TypeError, ValueError, workflow.Conflict) as exc:
        error = str(exc) if isinstance(exc, workflow.Conflict) else _("Reopen the form from the request card.")
        if values:
            ack(response_action="errors", errors={field: error})
        else:
            ack(response_action="update", view={**forms.loading(), "blocks": [forms.note(error)]})
        return
    ack()
    if not view.get("id") or not mark_processed(f"resolution:view:{view['id']}"):
        return
    try:
        if not _member(client, req, actor):
            raise workflow.Conflict(_("Could not verify team membership. Please try again."))
        if verb in ("send", "progress", "retry"):
            req = resolution_delivery.deliver(
                client, req, actor, draft, receipt_id=meta.get("receipt"), waiting_for=waiting, next_update=when,
            )
        elif verb == "link":
            req = _link(client, req, actor, values)
        elif verb == "handover":
            candidate = values.get("assignee", {}).get("user", {}).get("selected_user") or ""
            if not _member(client, req, candidate):
                raise workflow.Conflict(_("Choose someone in the team channel."))
            req = workflow.offer(req, actor, candidate)
            _notify(client, req, candidate, returned=False)
        elif verb == "wait":
            req = workflow.progress(req, actor, waiting, when)
        elif verb == "cancel":
            req = workflow.cancel(req, actor, _value(values, "reason"))
        else:
            raise workflow.Conflict(_("Reopen the form from the request card."))
        refresh_cards(client, req)
    except workflow.Conflict as exc:
        answer._ephemeral(client, req.team_channel_id, actor, str(exc), req.team_thread_ts)
    except (SlackClientError, OSError) as exc:
        logger.warning("delivery check failed request=%s kind=%s", req.pk, type(exc).__name__)
        answer._ephemeral(
            client, req.team_channel_id, actor, _("Could not verify the thread. Please try again."), req.team_thread_ts,
        )
