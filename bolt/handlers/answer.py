"""Handle replies, resolution and reopening from Slack."""

from __future__ import annotations

import hashlib
import logging
import random
from typing import Any

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy
from slack_bolt import Ack
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from bolt.blocks import answer_modal, clarify_modal, ephemeral, internal_post
from bolt.constants import (
    ANSWER_ANON_ACTION,
    ANSWER_ANON_BLOCK,
    ANSWER_FILES_ACTION,
    ANSWER_FILES_BLOCK,
    ANSWER_TEXT_ACTION,
    ANSWER_TEXT_BLOCK,
    CLARIFY_FILES_ACTION,
    CLARIFY_FILES_BLOCK,
    CLARIFY_TEXT_ACTION,
    CLARIFY_TEXT_BLOCK,
)
from core.db_resilience import retriable_db
from core.models import Request, RequestEpisodeKind, RequestStatus, Team
from core.services.i18n import activate_team_language
from core.services.idempotency import conditional_update, mark_processed
from core.services.mirror_pipeline import is_self_mirror
from core.services.ops_notify import notify_delivery_failure
from core.services.request_episodes import end_open_episode, open_episode
from core.services.mirror_files import (
    MIRROR_MAX_FILE_BYTES,
    collect_thread_image_files,
    upload_mirror_files,
)
from core.services.internal_card_status import card_fallback_text, sync_internal_card_reactions
from core.services.payload import PayloadError, decode_payload, encode_payload
from core.services.settings_resolver import get_trigger_prefix
from core.services.slack_profile import (
    fetch_author_profile,
    format_laconic_user_message,
)
from core.services.rich_text import rich_text_to_mrkdwn
from core.services.slack_text import escape_slack_text, truncate
from core.services.thread_routing import ThreadInUse, active_routes, other_route_message, reserve_reopen
from core.services.working_hours import compute_sla_deadline

logger = logging.getLogger("support_comms.answer")


def _safe_cache_get(key: str) -> Any:
    try:
        return cache.get(key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("ownership cache get failed (%s): %s — treated as miss", key, exc)
        return None


def _safe_cache_set(key: str, value: Any, ttl: int) -> None:
    try:
        cache.set(key, value, ttl)
    except Exception as exc:  # noqa: BLE001
        logger.warning("ownership cache set failed (%s): %s", key, exc)


# Bound pagination so a membership check cannot occupy the handler indefinitely.
_OWNERSHIP_MAX_PAGES = 100

# Base TTL for the internal-channel members cache, plus jitter. Without
# jitter, many cards/channels warmed at roughly the same time (after a
# restart/deploy) expire in sync — parallel clicks on different cards in the
# same second re-paginate conversations_members all at once (thundering
# herd). Jitter spreads the TTL expiry across different keys.
_OWNERSHIP_CACHE_TTL_SEC = 60
_OWNERSHIP_CACHE_JITTER_SEC = 15

# Durable "last known good" snapshot, separate from the short hot cache above.
# Only ever read when a LIVE Slack read just failed (API error or pagination
# safeguard trip) — bridges a brief Slack outage without hard-locking the
# whole team the instant Slack blips. The policy window is 15 minutes, not the
# previous 24h — using this snapshot to ALLOW is a degraded-allow (see
# `_user_in_internal_channel` docstring), not a denial fallback, so its
# window is a real exposure: a member removed from the channel mid-outage
# stays trusted for up to this long. 15 minutes comfortably outlasts a
# typical transient Slack API blip/rate-limit (seconds to a few minutes)
# without holding that trust for anywhere near a work shift.
_OWNERSHIP_DEGRADED_ALLOW_TTL_SEC = 15 * 60

_MEMBERSHIP_RETRY_TEXT = _lazy(
    ":warning: Could not verify channel membership right now — please try again "
    "in a minute."
)


@retriable_db(label="answer.get_request")
def _get_request(request_id: int) -> Request | None:
    return Request.objects.select_related("team").filter(pk=request_id).first()


def _resolve_request(request_id: int) -> Request | None:
    """Load the request and select its team's language for this interaction."""
    req = _get_request(request_id)
    if req is not None:
        activate_team_language(req.team)
    return req


def _user_in_internal_channel(
    client: WebClient,
    team: Team,
    user_id: str,
    *,
    denial_info: dict[str, bool] | None = None,
    channel_id: str | None = None,
) -> bool:
    """Membership in the team's internal channel = permission to answer/close.

    The only control over who can answer in the requester's thread on the
    bot's behalf. The channel's member list is cached briefly (60s ± up to
    15s jitter, see the TTL/jitter comment above), so repeated clicks don't
    hammer Slack.

    Degraded-allow on a live-read failure, not fail-closed — call this what
    it is. If a live Slack read is unavailable (a `conversations_members`
    error, or pagination breaking off at `_OWNERSHIP_MAX_PAGES`) AND
    the hot cache above is a miss, we do NOT treat the unverified state as a
    hard deny: we fall back to a `_OWNERSHIP_DEGRADED_ALLOW_TTL_SEC`-long
    "last known good" snapshot (the most recent FULL successful read, kept
    separately from the short hot cache) and ALLOW off of it if the user was
    in it — an intentional, time-boxed exception to "verify, don't trust a
    stale read", made to survive a brief Slack outage without locking out
    the whole team. Only if there is truly no snapshot to check against do
    we actually fail closed: deny with `denial_info["retryable"] = True` so
    the caller can show a "try again" message instead of "you don't have
    permission" — a Slack outage shouldn't look like a permissions problem
    to the operator. A CACHE failure (Redis unavailable for read/write) is a
    separate case and doesn't affect this decision — when the cache is
    unavailable we go straight to the Slack API and decide based on the
    actually-fetched member list, same as an ordinary cache miss. Tenant
    isolation is further enforced by the signed `private_metadata` and the
    fact that the buttons are only visible to channel members (on Slack's
    side).
    """
    channel = team.internal_channel_id if channel_id is None else channel_id
    if not channel:
        return False
    cache_key = f"ownercheck:members:{channel}"
    fallback_key = f"ownercheck:members:fallback:{channel}"
    members = _safe_cache_get(cache_key)
    if members is None:
        try:
            collected: set[str] = set()
            cursor = ""
            for _ in range(_OWNERSHIP_MAX_PAGES):
                resp = client.conversations_members(
                    channel=channel, limit=200, cursor=cursor or None
                )
                collected.update(resp.get("members") or [])
                cursor = (resp.get("response_metadata") or {}).get("next_cursor") or ""
                if not cursor:
                    break
            if cursor:
                logger.warning(
                    "ownership check: members list truncated at %s pages for %s "
                    "(>%s members) — live read unusable, trying degraded-allow snapshot",
                    _OWNERSHIP_MAX_PAGES,
                    channel,
                    _OWNERSHIP_MAX_PAGES * 200,
                )
                return _degraded_allow_or_deny(fallback_key, user_id, channel, denial_info)
            members = list(collected)
            ttl = _OWNERSHIP_CACHE_TTL_SEC + random.randint(
                -_OWNERSHIP_CACHE_JITTER_SEC, _OWNERSHIP_CACHE_JITTER_SEC
            )
            _safe_cache_set(cache_key, members, ttl)
            _safe_cache_set(fallback_key, members, _OWNERSHIP_DEGRADED_ALLOW_TTL_SEC)
        except SlackApiError as exc:
            logger.warning(
                "ownership check failed for %s: %s — live read unusable, "
                "trying degraded-allow snapshot",
                channel, exc.response.get("error"),
            )
            return _degraded_allow_or_deny(fallback_key, user_id, channel, denial_info)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "ownership check error for %s: %s — live read unusable, "
                "trying degraded-allow snapshot",
                channel, exc,
            )
            return _degraded_allow_or_deny(fallback_key, user_id, channel, denial_info)
    allowed = user_id in members
    if not allowed:
        from core.services.log_redact import pseudonymize

        logger.info(
            "ownership check denied: user=%s not in internal channel %s (team=%s)",
            pseudonymize(user_id), channel, team.trigger,
        )
    return allowed


def _degraded_allow_or_deny(
    fallback_key: str,
    user_id: str,
    channel: str,
    denial_info: dict[str, bool] | None,
) -> bool:
    """Second half of the degraded-allow path above: use the durable "last
    known good" snapshot (at most `_OWNERSHIP_DEGRADED_ALLOW_TTL_SEC` old) if
    we have one and ALLOW/deny off of it — this is the actual degraded-allow
    decision, not a fail-closed one. Only truly fail closed (deny with
    `retryable=True`) if there is no snapshot at all to decide from."""
    fallback_members = _safe_cache_get(fallback_key)
    if fallback_members is not None:
        allowed = user_id in fallback_members
        logger.warning(
            "ownership check: degraded-allow decision from last known-good "
            "snapshot for %s (allowed=%s) after a live read failure",
            channel, allowed,
        )
        if not allowed:
            from core.services.log_redact import pseudonymize

            logger.info(
                "ownership check denied (degraded-allow snapshot): user=%s not in %s",
                pseudonymize(user_id), channel,
            )
        return allowed
    logger.warning(
        "ownership check: no live read and no degraded-allow snapshot for %s "
        "— fail-closed, denying with a retryable error",
        channel,
    )
    if denial_info is not None:
        denial_info["retryable"] = True
    return False


def _body_message_ts(body: dict | None) -> str:
    container = (body or {}).get("container") or {}
    ts = container.get("message_ts") or ((body or {}).get("message") or {}).get("ts")
    return str(ts or "")


def _interaction_target(body: dict | None, req: Request) -> tuple[str, str | None]:
    """Send permission errors back to the channel where the click occurred."""
    container = (body or {}).get("container") or {}
    channel = container.get("channel_id") or ((body or {}).get("channel") or {}).get("id")
    return str(channel or req.team_channel_id), container.get("thread_ts") or None


def _deny_if_not_member(
    client: WebClient,
    req: Request,
    acting_user: str,
    hard_denial_text: str,
    body: dict | None = None,
) -> bool:
    """Shared guard for every answer-flow button/submit handler. Sends the
    ephemeral denial and returns `True` if the caller must stop. Distinguishes
    a genuine "not a member" denial from a retryable one (membership could not
    be verified — Slack API error or truncated pagination with no fallback
    snapshot, see `_user_in_internal_channel`)."""
    denial_info: dict[str, bool] = {}
    if _user_in_internal_channel(
        client, req.team, acting_user, denial_info=denial_info, channel_id=req.team_channel_id,
    ):
        return False
    text = str(_MEMBERSHIP_RETRY_TEXT) if denial_info.get("retryable") else hard_denial_text
    channel, thread_ts = _interaction_target(body, req)
    _ephemeral(client, channel, acting_user, text, thread_ts=thread_ts)
    return True


def _answer_event_key(request_id: int, view: dict, text: str) -> str:
    """Use the same key for retries of one submission."""
    view_id = view.get("id") or ""
    if view_id:
        return f"answer:view:{view_id}"
    digest = hashlib.sha1(f"{request_id}:{text}".encode()).hexdigest()
    return f"answer:req:{request_id}:{digest}"


_SOURCE_TEXT_LIMIT = 2900
_SOURCE_TRUNCATE_SUFFIX = _lazy(" … (text truncated)")


def _post_source_answer(
    client: WebClient,
    req: Request,
    source_text: str,
    *,
    anonymous_username: str | None = None,
    metadata: dict | None = None,
) -> Any:
    """Post an answer to its source thread, optionally on the team's behalf."""
    post_kwargs: dict[str, Any] = {
        "channel": req.source_channel_id,
        "thread_ts": req.source_root_ts,
        "text": source_text,
        "unfurl_links": False,
        "unfurl_media": False,
    }
    if metadata is not None:
        post_kwargs["metadata"] = metadata
    if anonymous_username is not None:
        post_kwargs["username"] = anonymous_username
        post_kwargs["icon_emoji"] = ":robot_face:"
    return client.chat_postMessage(**post_kwargs)


def _clarify_event_key(request_id: int, view: dict, text: str) -> str:
    view_id = view.get("id") or ""
    if view_id:
        return f"clarify:view:{view_id}"
    digest = hashlib.sha1(f"{request_id}:{text}".encode()).hexdigest()
    return f"clarify:req:{request_id}:{digest}"


def _post_internal_thread_copy(
    client: WebClient,
    req: Request,
    text: str,
    *,
    log_label: str,
) -> None:
    """Keep a copy in the team thread if Slack accepts it."""
    if not req.internal_thread_ts:
        return
    try:
        client.chat_postMessage(
            channel=req.team_channel_id,
            thread_ts=req.internal_thread_ts,
            text=text,
            unfurl_links=False,
            unfurl_media=False,
        )
    except SlackApiError as exc:
        logger.debug("%s (internal) failed: %s", log_label, exc.response.get("error"))


def _forward_selected_attachments(
    client: WebClient,
    req: Request,
    responder: str,
    selected_file_ids: set[str],
    *,
    log_label: str = "answer",
) -> str:
    """Forward only the images selected by the responder."""
    if not selected_file_ids:
        return ""

    channel = req.team_channel_id
    try:
        thread_files = collect_thread_image_files(
            client,
            channel_id=channel,
            thread_ts=req.internal_thread_ts,
            request_id=req.id,
        )
    except SlackApiError as exc:
        logger.warning(
            "%s attachments re-scan failed req=%s: %s",
            log_label,
            req.id,
            exc.response.get("error") if exc.response else exc,
        )
        _ephemeral(client, channel, responder,
                   _(":warning: Failed to re-read attachments — files not attached."))
        return ""
    except Exception:  # noqa: BLE001
        logger.exception("%s attachments re-scan error req=%s", log_label, req.id)
        _ephemeral(client, channel, responder,
                   _(":warning: Failed to re-read attachments — files not attached."))
        return ""

    selected_files = [f for f in thread_files if f.get("id") in selected_file_ids]
    if not selected_files:
        _ephemeral(client, channel, responder,
                   _(":warning: Some files are unavailable — attachments not attached."))
        return ""

    oversize = [
        f for f in selected_files
        if isinstance(f.get("size"), int) and f["size"] > MIRROR_MAX_FILE_BYTES
    ]
    to_upload = [f for f in selected_files if f not in oversize]
    if oversize:
        _ephemeral(
            client, channel, responder,
            _(":warning: %(count)s file(s) over 50 MB — not attached.")
            % {"count": len(oversize)},
        )
    if not to_upload:
        return ""

    result = upload_mirror_files(
        client,
        channel_id=req.source_channel_id,
        thread_ts=req.source_root_ts,
        files=to_upload,
    )

    if result.failed:
        if result.permanent:
            _ephemeral(
                client, channel, responder,
                _(":x: Some files are unavailable / no access — not all attachments attached."),
            )
        else:
            _ephemeral(
                client, channel, responder,
                _(":warning: Failed to attach some files — try again in a separate answer."),
            )

    if result.uploaded:
        logger.info(
            "%s attachments forwarded req=%s file_ids=%s",
            log_label,
            req.id,
            result.uploaded,
        )
        return _("\n_+%(count)s attachment(s)_") % {"count": len(result.uploaded)}
    return ""


def handle_clarify_button(ack: Ack, body: dict, client: WebClient) -> None:
    ack()
    trigger_id = body["trigger_id"]
    action = body["actions"][0]
    try:
        request_id = int(action["value"])
    except (ValueError, TypeError):
        return

    req = _resolve_request(request_id)
    if req is None:
        return

    acting_user = body["user"]["id"]
    if is_self_mirror(req):
        _ephemeral(client, req.source_channel_id, acting_user,
                   _("Write directly in this thread. Everyone is already here."), req.source_root_ts)
        return
    if req.resolution_workflow:
        return
    if _deny_if_not_member(
        client, req, acting_user,
        _(":no_entry: This action is only available to team members."),
        body=body,
    ):
        return

    if req.status == RequestStatus.CLOSED:
        _ephemeral(
            client,
            req.team_channel_id,
            acting_user,
            _(":lock: The request is already closed."),
        )
        return

    pm = encode_payload({"request_id": request_id, "internal_thread_ts": req.internal_thread_ts})

    image_files: list[dict] = []
    try:
        image_files = collect_thread_image_files(
            client,
            channel_id=req.team_channel_id,
            thread_ts=req.internal_thread_ts,
            request_id=request_id,
        )
    except SlackApiError as exc:
        logger.warning(
            "clarify attachments scan failed req=%s: %s",
            request_id,
            exc.response.get("error") if exc.response else exc,
        )
        _ephemeral(
            client,
            req.team_channel_id,
            acting_user,
            _(
                ":warning: Failed to read attachments in the thread — you can still "
                "send the clarification, but files can't be selected right now."
            ),
        )
    except Exception:  # noqa: BLE001
        logger.exception("clarify attachments scan error req=%s", request_id)
        _ephemeral(
            client,
            req.team_channel_id,
            acting_user,
            _(
                ":warning: Failed to read attachments in the thread — you can still "
                "send the clarification, but files can't be selected right now."
            ),
        )

    try:
        client.views_open(
            trigger_id=trigger_id,
            view=clarify_modal.build(
                request_id=request_id, private_metadata=pm, files=image_files
            ),
        )
    except SlackApiError as exc:
        logger.warning("views.open clarify failed: %s", exc.response.get("error"))


def _log_source_delivery_failure(req: Request, err: str, *, kind: str) -> None:
    logger.error(
        "post %s to source failed for #%s: %s (source_channel=%s thread_ts=%s team=%s)",
        kind, req.id, err, req.source_channel_id, req.source_root_ts, req.team.trigger,
    )


def handle_clarify_submit(ack: Ack, body: dict, view: dict, client: WebClient) -> None:
    values = view["state"]["values"]
    try:
        pm = decode_payload(view["private_metadata"])
    except PayloadError:
        ack(
            response_action="errors",
            errors={CLARIFY_TEXT_BLOCK: _("Session expired. Close the window and reopen it.")},
        )
        return
    request_id = pm["request_id"]

    text = (
        values.get(CLARIFY_TEXT_BLOCK, {})
        .get(CLARIFY_TEXT_ACTION, {})
        .get("value")
        or ""
    ).strip()
    if not text:
        ack(
            response_action="errors",
            errors={CLARIFY_TEXT_BLOCK: _("Write what you need to ask the author.")},
        )
        return

    selected_file_ids = {
        opt.get("value")
        for opt in (
            values.get(CLARIFY_FILES_BLOCK, {})
            .get(CLARIFY_FILES_ACTION, {})
            .get("selected_options")
            or []
        )
        if opt.get("value")
    }

    req = _resolve_request(request_id)
    if req is None:
        ack(response_action="errors", errors={CLARIFY_TEXT_BLOCK: _("Request deleted.")})
        return
    if is_self_mirror(req):
        ack(response_action="errors", errors={CLARIFY_TEXT_BLOCK: _(
            "Copy your draft and post it in the thread. Everyone is already here."
        )})
        return
    if req.resolution_workflow:
        ack(response_action="errors", errors={CLARIFY_TEXT_BLOCK: _("Reopen the form from the request card.")})
        return
    if req.status == RequestStatus.CLOSED:
        ack(response_action="errors", errors={CLARIFY_TEXT_BLOCK: _("Request already closed.")})
        return

    ack()

    responder = body["user"]["id"]
    if _deny_if_not_member(
        client, req, responder,
        _(":no_entry: Only a team member can ask for clarification."),
    ):
        return

    if not mark_processed(_clarify_event_key(request_id, view, text)):
        logger.info("duplicate clarify submit for request #%s — skip", request_id)
        return

    responder_profile = fetch_author_profile(client, responder)
    safe_body = truncate(escape_slack_text(text), _SOURCE_TEXT_LIMIT, suffix=_SOURCE_TRUNCATE_SUFFIX)
    source_text = format_laconic_user_message(
        responder, responder_profile.name, safe_body, escape=False
    )

    try:
        client.chat_postMessage(
            channel=req.source_channel_id,
            thread_ts=req.source_root_ts,
            text=source_text,
            username=_("Team %(trigger)s") % {"trigger": f"{get_trigger_prefix(req.team)}{req.team.trigger}"},
            icon_emoji=":robot_face:",
            unfurl_links=False,
            unfurl_media=False,
        )
    except SlackApiError as exc:
        err = exc.response.get("error") if exc.response else str(exc)
        _log_source_delivery_failure(req, err, kind="clarify")
        notify_delivery_failure(client, req, err, kind="clarify")
        _ephemeral(
            client,
            req.team_channel_id,
            responder,
            _(":x: Failed to send the clarification to the source thread."),
        )
        return

    now = timezone.now()
    req.last_activity_at = now
    req.last_clarify_at = now
    req.save(update_fields=["last_activity_at", "last_clarify_at"])

    attachments_note = _forward_selected_attachments(
        client, req, responder, selected_file_ids, log_label="clarify"
    )

    _post_internal_thread_copy(
        client,
        req,
        format_laconic_user_message(
            responder,
            responder_profile.name,
            safe_body,
            suffix=attachments_note,
            escape=False,
        ),
        log_label="clarify copy",
    )


def handle_answer_button(ack: Ack, body: dict, client: WebClient) -> None:
    ack()
    trigger_id = body["trigger_id"]
    action = body["actions"][0]
    try:
        request_id = int(action["value"])
    except (ValueError, TypeError):
        return

    req = _resolve_request(request_id)
    if req is None or req.resolution_workflow:
        return

    acting_user = body["user"]["id"]
    if is_self_mirror(req):
        _ephemeral(client, req.source_channel_id, acting_user,
                   _("Write directly in this thread. Everyone is already here."), req.source_root_ts)
        return
    if _deny_if_not_member(
        client, req, acting_user,
        _(":no_entry: This action is only available to team members."),
        body=body,
    ):
        return

    if req.status == RequestStatus.CLOSED:
        _ephemeral(client, req.team_channel_id, acting_user,
                   _(":lock: The request is already closed."))
        return

    pm = encode_payload({"request_id": request_id, "internal_thread_ts": req.internal_thread_ts})

    # Open within Slack's three-second limit. Load attachments after the modal opens.
    try:
        opened = client.views_open(
            trigger_id=trigger_id,
            view=answer_modal.build(request_id=request_id, private_metadata=pm, files=[]),
        )
    except SlackApiError as exc:
        logger.warning("views.open answer failed: %s", exc.response.get("error"))
        return

    view_id = None
    if opened:
        view_id = (opened.get("view") or {}).get("id")

    image_files: list[dict] = []
    try:
        image_files = collect_thread_image_files(
            client,
            channel_id=req.team_channel_id,
            thread_ts=req.internal_thread_ts,
            request_id=request_id,
        )
    except SlackApiError as exc:
        logger.warning(
            "answer attachments scan failed req=%s: %s",
            request_id,
            exc.response.get("error") if exc.response else exc,
        )
        _ephemeral(
            client,
            req.team_channel_id,
            acting_user,
            _(
                ":warning: Failed to read attachments in the thread — you can still "
                "send the answer, but files can't be selected right now."
            ),
        )
    except Exception:  # noqa: BLE001
        logger.exception("answer attachments scan error req=%s", request_id)
        _ephemeral(
            client,
            req.team_channel_id,
            acting_user,
            _(
                ":warning: Failed to read attachments in the thread — you can still "
                "send the answer, but files can't be selected right now."
            ),
        )

    if image_files and view_id:
        try:
            client.views_update(
                view_id=view_id,
                view=answer_modal.build(
                    request_id=request_id, private_metadata=pm, files=image_files
                ),
            )
        except SlackApiError as exc:
            logger.warning(
                "views.update answer attachments failed req=%s: %s",
                request_id,
                exc.response.get("error") if exc.response else exc,
            )


def handle_answer_submit(ack: Ack, body: dict, view: dict, client: WebClient) -> None:
    values = view["state"]["values"]
    try:
        pm = decode_payload(view["private_metadata"])
    except PayloadError:
        ack(
            response_action="errors",
            errors={ANSWER_TEXT_BLOCK: _("Session expired. Close the window and reopen it.")},
        )
        return
    request_id = pm["request_id"]

    answer_field = values.get(ANSWER_TEXT_BLOCK, {}).get(ANSWER_TEXT_ACTION, {})
    text = (
        rich_text_to_mrkdwn(answer_field.get("rich_text_value"))
        or answer_field.get("value")
        or ""
    ).strip()
    if not text:
        ack(
            response_action="errors",
            errors={ANSWER_TEXT_BLOCK: _("Can't send an empty answer.")},
        )
        return

    anon_opts = (
        values.get(ANSWER_ANON_BLOCK, {})
        .get(ANSWER_ANON_ACTION, {})
        .get("selected_options")
        or []
    )
    anon = bool(anon_opts)

    # Which attachments the operator marked for forwarding to the source thread.
    selected_file_ids = {
        opt.get("value")
        for opt in (
            values.get(ANSWER_FILES_BLOCK, {})
            .get(ANSWER_FILES_ACTION, {})
            .get("selected_options")
            or []
        )
        if opt.get("value")
    }

    req = _resolve_request(request_id)
    if req is None:
        ack(
            response_action="errors",
            errors={ANSWER_TEXT_BLOCK: _("Request deleted.")},
        )
        return
    if is_self_mirror(req):
        ack(response_action="errors", errors={ANSWER_TEXT_BLOCK: _(
            "Copy your draft and post it in the thread. Everyone is already here."
        )})
        return
    if req.resolution_workflow:
        ack(response_action="errors", errors={ANSWER_TEXT_BLOCK: _("Reopen the form from the request card.")})
        return
    if req.status == RequestStatus.CLOSED:
        ack(
            response_action="errors",
            errors={ANSWER_TEXT_BLOCK: _("Request already closed.")},
        )
        return

    ack()

    responder = body["user"]["id"]

    if _deny_if_not_member(
        client, req, responder,
        _(":no_entry: Only a team member can answer."),
    ):
        return

    if not mark_processed(_answer_event_key(request_id, view, text)):
        logger.info("duplicate answer submit for request #%s — skip", request_id)
        return

    text = truncate(text, _SOURCE_TEXT_LIMIT, suffix=_SOURCE_TRUNCATE_SUFFIX)

    responder_profile = fetch_author_profile(client, responder)
    if anon:
        source_text = escape_slack_text(text)
        internal_suffix = _(" _(anonymous)_")
    else:
        source_text = format_laconic_user_message(responder, responder_profile.name, text)
        internal_suffix = ""

    anonymous_username = (
        _("Team %(trigger)s")
        % {"trigger": f"{get_trigger_prefix(req.team)}{req.team.trigger}"}
        if anon
        else None
    )

    try:
        _post_source_answer(
            client,
            req,
            source_text,
            anonymous_username=anonymous_username,
        )
    except SlackApiError as exc:
        err = exc.response.get("error") if exc.response else str(exc)
        _log_source_delivery_failure(req, err, kind="answer")
        notify_delivery_failure(client, req, err, kind="answer")
        _ephemeral(client, req.team_channel_id, responder,
                   _(":x: Failed to send the answer to the source thread."))
        return

    # Another action may have changed the request while Slack was posting the reply.
    now = timezone.now()
    if req.answered_at is None and req.created_at is not None:
        delta = (now - req.created_at).total_seconds()
        req.first_response_seconds = max(int(delta), 0)
    if not req.answered_by_user_id:
        req.answered_by_user_id = responder
    req.answered_at = now
    req.last_activity_at = now
    req.last_clarify_at = None
    req.status = RequestStatus.ANSWERED
    with transaction.atomic():
        applied = conditional_update(
            Request.objects.filter(pk=req.id).exclude(status=RequestStatus.CLOSED),
            status=req.status,
            answered_at=req.answered_at,
            answered_by_user_id=req.answered_by_user_id,
            first_response_seconds=req.first_response_seconds,
            last_activity_at=req.last_activity_at,
            last_clarify_at=req.last_clarify_at,
        )
    if applied != 1:
        logger.info(
            "answer submit: request #%s closed concurrently — skip status revert",
            req.id,
        )
        return

    try:
        client.chat_update(
            channel=req.team_channel_id,
            ts=req.internal_thread_ts,
            blocks=internal_post.build(req),
            text=card_fallback_text(req),
        )
    except SlackApiError as exc:
        logger.debug("meta-post update failed: %s", exc.response.get("error"))

    sync_internal_card_reactions(client, req)

    # 4. Forward ONLY the attachments the operator marked to the source
    # thread. This happens AFTER the text is posted and mark_processed —
    # a resubmit won't reach here (idempotency), so no duplicates.
    attachments_note = _forward_selected_attachments(
        client, req, responder, selected_file_ids
    )

    _post_internal_thread_copy(
        client,
        req,
        format_laconic_user_message(
            responder,
            responder_profile.name,
            text,
            suffix=f"{attachments_note}{internal_suffix}",
        ),
        log_label="answer copy",
    )

    try:
        client.reactions_remove(
            channel=req.source_channel_id,
            name="inbox_tray",
            timestamp=req.source_invocation_ts,
        )
    except SlackApiError as exc:
        logger.debug("reactions_remove failed for #%s: %s", req.id, exc.response.get("error"))
    try:
        client.reactions_add(
            channel=req.source_channel_id,
            name="white_check_mark",
            timestamp=req.source_invocation_ts,
        )
    except SlackApiError as exc:
        logger.debug("reactions_add failed for #%s: %s", req.id, exc.response.get("error"))


def handle_reopen_button(ack: Ack, body: dict, client: WebClient) -> None:
    ack()
    action = body["actions"][0]
    try:
        request_id = int(action["value"])
    except (ValueError, TypeError):
        return

    req = _resolve_request(request_id)
    if req is None or req.resolution_workflow:
        return

    acting_user = body["user"]["id"]
    if _deny_if_not_member(
        client, req, acting_user,
        _(":no_entry: This action is only available to team members."),
        body=body,
    ):
        return

    now = timezone.now()
    # A reopened request gets a new deadline measured from the time it reopened.
    try:
        new_deadline = compute_sla_deadline(req.urgency, team=req.team, now=now)
    except (ValueError, RuntimeError) as exc:
        logger.error("SLA recompute on reopen failed for #%s: %s", req.id, exc)
        channel, thread = _interaction_target(body, req)
        _ephemeral(client, channel, acting_user, _(
            "Could not calculate the new deadline. Check the team's working hours."
        ), thread_ts=thread)
        return

    try:
        with transaction.atomic():
            closed = Request.objects.filter(pk=req.id, status=RequestStatus.CLOSED, work_period=req.work_period)
            current = closed.select_for_update().first()
            if current is None:
                return
            reserve_reopen(current)
            applied = conditional_update(
                closed,
                status=RequestStatus.OPEN,
                work_period=req.work_period + 1,
                closed_at=None,
                closed_notice_sent_at=None,
                closed_notice_channel_id="",
                closed_notice_ts="",
                sla_deadline=new_deadline,
                sla_breach_notified_at=None,
                idle_reminded_at=None,
                last_activity_at=now,
            )
            if applied != 1:
                return
            req.work_period += 1
            req.sla_deadline = new_deadline
            end_open_episode(req, "reopened")
            open_episode(req, RequestEpisodeKind.REOPEN, actor_user_id=acting_user)
    except (IntegrityError, ThreadInUse) as exc:
        if isinstance(exc, IntegrityError) and not active_routes(
            req.source_channel_id, req.source_root_ts,
        ).exclude(pk=req.pk).exists():
            raise
        channel, thread = _interaction_target(body, req)
        _ephemeral(client, channel, acting_user, other_route_message(), thread_ts=thread)
        return

    notice_channel_id = req.closed_notice_channel_id
    notice_ts = req.closed_notice_ts

    req.status = RequestStatus.OPEN
    req.closed_at = None
    req.closed_notice_sent_at = None
    req.closed_notice_channel_id = ""
    req.closed_notice_ts = ""
    req.sla_breach_notified_at = None
    req.last_activity_at = now

    ephemeral.delete_prompt_message(
        client,
        notice_channel_id or _interaction_target(body, req)[0],
        notice_ts or _body_message_ts(body),
    )

    try:
        client.chat_update(
            channel=req.team_channel_id,
            ts=req.internal_thread_ts,
            blocks=internal_post.build(req),
            text=card_fallback_text(req),
        )
    except SlackApiError as exc:
        logger.debug("reopen card update failed for #%s: %s", req.id, exc.response.get("error"))

    sync_internal_card_reactions(client, req)

    try:
        client.chat_postMessage(
            channel=req.source_channel_id,
            thread_ts=req.source_root_ts,
            text=_(
                ":arrows_counterclockwise: Request #%(id)s is back in progress — "
                "continue in this thread."
            )
            % {"id": req.id},
            unfurl_links=False,
            unfurl_media=False,
        )
    except SlackApiError as exc:
        logger.warning("reopen notice failed for #%s: %s", req.id, exc.response.get("error"))

    from core.services.log_redact import pseudonymize

    logger.info("request #%s reopened by %s", req.id, pseudonymize(acting_user))


def handle_mark_answered_button(ack: Ack, body: dict, client: WebClient) -> None:
    """Resolve a request answered directly in a shared thread."""
    ack()
    action = body["actions"][0]
    try:
        request_id = int(action["value"])
    except (ValueError, TypeError):
        return

    req = _resolve_request(request_id)
    if req is None or req.resolution_workflow or req.status == RequestStatus.CLOSED:
        return

    responder = body["user"]["id"]
    if _deny_if_not_member(
        client, req, responder,
        _(":no_entry: Only a team member can mark «Answered»."),
        body=body,
    ):
        return

    if req.status == RequestStatus.ANSWERED:
        return

    now = timezone.now()
    if req.answered_at is None and req.created_at is not None:
        req.first_response_seconds = max(int((now - req.created_at).total_seconds()), 0)
    req.answered_by_user_id = req.answered_by_user_id or responder
    req.answered_at = now
    req.last_activity_at = now
    req.last_clarify_at = None
    req.status = RequestStatus.ANSWERED
    applied = conditional_update(
        Request.objects.filter(pk=req.id).exclude(status=RequestStatus.CLOSED),
        status=req.status,
        answered_at=req.answered_at,
        answered_by_user_id=req.answered_by_user_id,
        first_response_seconds=req.first_response_seconds,
        last_activity_at=req.last_activity_at,
        last_clarify_at=req.last_clarify_at,
    )
    if applied != 1:
        return

    try:
        client.chat_update(
            channel=req.team_channel_id,
            ts=req.internal_thread_ts,
            blocks=internal_post.build(req),
            text=card_fallback_text(req),
        )
    except SlackApiError as exc:
        logger.debug("mark-answered card update failed for #%s: %s", req.id, exc.response.get("error"))

    sync_internal_card_reactions(client, req)


def handle_close_button(ack: Ack, body: dict, client: WebClient) -> None:
    ack()
    action = body["actions"][0]
    try:
        request_id = int(action["value"])
    except (ValueError, TypeError):
        return

    req = _resolve_request(request_id)
    if req is None or req.resolution_workflow or req.status == RequestStatus.CLOSED:
        return

    responder = body["user"]["id"]
    if _deny_if_not_member(
        client, req, responder,
        _(":no_entry: Only a team member can close."),
        body=body,
    ):
        return

    had_answer = req.answered_at is not None

    now = timezone.now()
    closed = conditional_update(
        Request.objects.filter(pk=request_id).exclude(status=RequestStatus.CLOSED),
        status=RequestStatus.CLOSED,
        closed_at=now,
    )
    if closed != 1:
        return

    req.status = RequestStatus.CLOSED
    req.closed_at = now
    end_open_episode(req, "closed")

    try:
        client.chat_update(
            channel=req.team_channel_id,
            ts=req.internal_thread_ts,
            blocks=internal_post.build(req),
            text=card_fallback_text(req),
        )
    except SlackApiError as exc:
        logger.debug("close card update failed for #%s: %s", req.id, exc.response.get("error"))

    sync_internal_card_reactions(client, req)

    closer_profile = fetch_author_profile(client, responder)
    source_close = format_laconic_user_message(
        responder,
        closer_profile.name,
        _("if you have an important clarification, send it directly in this thread"),
        escape=False,
    )
    try:
        client.chat_postMessage(
            channel=req.source_channel_id,
            thread_ts=req.source_root_ts,
            text=(
                f"{source_close}\n"
                + (
                    _(":lock: #%(id)s closed.") % {"id": req.id}
                    if had_answer
                    else _(":lock: #%(id)s closed without an answer.") % {"id": req.id}
                )
            ),
            unfurl_links=False,
            unfurl_media=False,
        )
    except SlackApiError as exc:
        logger.warning(
            "close notice (source) failed for #%s: %s", req.id, exc.response.get("error")
        )


def _ephemeral(
    client: WebClient, channel: str, user: str, text: str, thread_ts: str | None = None
) -> None:
    kwargs: dict = {"channel": channel, "user": user, "text": text}
    if thread_ts:
        kwargs["thread_ts"] = thread_ts
    try:
        client.chat_postEphemeral(**kwargs)
    except SlackApiError as exc:
        logger.debug("ephemeral delivery failed in %s: %s", channel, exc.response.get("error"))
