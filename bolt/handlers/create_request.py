"""Route intake steps and create the request once the user confirms."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from django.db import IntegrityError, close_old_connections, transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from slack_bolt import Ack
from slack_sdk.errors import SlackApiError, SlackRequestError
from slack_sdk.web import WebClient

from bolt.blocks import ephemeral, intake_wizard, internal_post, request_modal
from bolt.constants import (
    CREATE_MODAL_BACK_ACTION,
    CREATE_DETAILS_ACTION,
    CREATE_DETAILS_BLOCK,
    CREATE_OTDEL_ACTION,
    CREATE_OTDEL_BLOCK,
    CREATE_URGENT_ACTION,
    CREATE_URGENT_BLOCK,
    CREATE_ZONE_ACTION,
    CREATE_ZONE_BLOCK,
    INTAKE_PATH_ACTION,
    INTAKE_PATH_BACK_ACTION,
    INTAKE_PATH_BLOCK,
    INTAKE_ZONE_ACTION,
    INTAKE_ZONE_BACK_ACTION,
    INTAKE_ZONE_BLOCK,
)
from bolt.handlers.trigger_message import _cap_tail
from bolt.handlers.resolution_intake import delivery_metadata, open_draft, prepare, recall, remember
from core.db_resilience import retriable_db
from core.models import (
    DutyCalendar,
    IntakeOutcomeLog,
    IntakePath,
    Request,
    RequestStatus,
    RequestUrgency,
    Team,
    Zone,
    ZoneOutcomeType,
)
from core.services.duty.roster import get_roster_duty
from core.services.duty.shifts import shift_recipients
from core.services.idempotency import mark_processed
from core.services.i18n import activate_team_language
from core.services.intake import (
    format_duty_mention,
    has_direct_outcome,
    needs_request,
    instant_reply,
    request_duty_role,
    resolve_outcome,
)
from core.services.internal_card_status import sync_internal_card_reactions
from core.services.ops_notify import notify_delivery_failure
from core.services.payload import PayloadError, decode_payload, encode_payload
from core.services.settings_resolver import (
    get_downtime_message,
    get_downtime_mode,
    get_trigger_prefix,
)
from core.services.slack_profile import (
    SlackAuthorProfile,
    fetch_author_profile,
    fetch_user_display_name,
    format_slack_user_profile_link,
)
from core.services.slack_text import escape_slack_text
from core.services.slack_delivery import confirmed_message_ts, definite_rejection, single_attempt
from core.services.thread_routing import ACTIVE, ThreadInUse, active_routes, other_route_message, reserve_threads
from core.services.working_hours import compute_sla_deadline

logger = logging.getLogger("support_comms.create_request")

# Bound the encoded state again after adding the draft. Slack limits view metadata.
_METADATA_TOKEN_BUDGET = 2900



@retriable_db(label="create_request.get_team")
def _get_team(team_id: int) -> Team | None:
    return Team.objects.filter(pk=team_id).first()


def _resolve_team(team_id: int) -> Team | None:
    team = _get_team(team_id)
    if team is not None:
        activate_team_language(team)
    return team


@retriable_db(label="create_request.get_zone")
def _get_zone(zone_id: int, team: Team) -> Zone | None:
    return (
        Zone.objects.filter(pk=zone_id, team=team, is_active=True, parent__isnull=True)
        .select_related("duty_calendar")
        .first()
    )


def _route_changed(team: Team, payload: dict) -> bool:
    return (
        bool(payload.get("resolution_workflow")) != team.resolution_workflow
        or payload.get("destination", team.internal_channel_id) != team.internal_channel_id
    )


def _route_changed_message() -> str:
    return _("The team's settings changed. Nothing was sent. Call the bot again to confirm the destination.")


def _build_request_modal_view(
    team: Team,
    payload: dict,
    private_metadata: str,
    *,
    preselected_zone: Zone | None = None,
    direct_path: IntakePath | None = None,
    preselect_urgent: bool = False,
    department_options: list[dict[str, Any]] | None = None,
    back_action_id: str | None = CREATE_MODAL_BACK_ACTION,
) -> dict:
    if preselected_zone is not None:
        zones = [preselected_zone]
    elif direct_path is not None:
        zones = []
    else:
        zones = list(team.zones.filter(is_active=True, parent__isnull=True).order_by("sort_order", "name"))
    draft = recall(payload) if team.resolution_workflow else {}
    author = draft.get("author", "")
    return request_modal.build(
        zones=zones,
        prefilled_question=(
            draft.get("addition", "") if team.resolution_workflow else payload.get("tail", "")
        ),
        private_metadata=private_metadata,
        preselected_zone_id=(preselected_zone.id if preselected_zone is not None
                             else zones[0].id if team.resolution_workflow and len(zones) == 1 else None),
        show_zone_block=direct_path is None and not payload.get("unsure"),
        department_options=department_options,
        selected_path_name=direct_path.name
        if direct_path is not None
        else (_("The team will choose the right topic") if payload.get("unsure") else None),
        preselect_urgent=preselect_urgent,
        back_action_id=back_action_id,
        resolution_workflow=team.resolution_workflow,
        source_question=draft.get("question", ""),
        original_author=author if author != payload.get("requested_by") else "",
        source_link=(f"https://slack.com/archives/{payload['channel']}/p{payload['thread_ts'].replace('.', '')}"),
        destination=f"{get_trigger_prefix(team)}{team.trigger}" if team.resolution_workflow else "",
        same_channel=payload["channel"] == team.internal_channel_id,
    )


def _body_prompt_ts(body: dict) -> str:
    container = body.get("container") or {}
    ts = container.get("message_ts")
    if ts:
        return str(ts)
    message = body.get("message") or {}
    return str(message.get("ts") or "")


def _post_in_thread(
    client: WebClient, payload: dict, text: str, blocks: list | None = None
) -> None:
    try:
        client.chat_postMessage(
            channel=payload["channel"],
            thread_ts=payload.get("thread_ts") or None,
            text=text,
            blocks=blocks,
            unfurl_links=False,
            unfurl_media=False,
        )
    except SlackApiError as exc:
        logger.debug("prompt fallback post failed: %s", exc.response.get("error"))


def _replace_prompt(
    client: WebClient, payload: dict, text: str, blocks: list | None = None
) -> None:
    """Replace the prompt in place so the thread keeps a single status message."""
    if ephemeral.update_prompt_message(
        client,
        payload.get("channel", ""),
        payload.get("prompt_ts", ""),
        text=text,
        blocks=blocks,
    ):
        return
    _post_in_thread(client, payload, text, blocks)


def handle_create_button(ack: Ack, body: dict, client: WebClient) -> None:
    ack()
    if get_downtime_mode():
        # Downtime can start while a prompt is open. Recheck before opening the form.
        try:
            fb_payload = decode_payload(body["actions"][0]["value"])
        except (PayloadError, IndexError, KeyError):
            return
        _replace_prompt(
            client,
            {**fb_payload, "prompt_ts": _body_prompt_ts(body)},
            get_downtime_message(),
        )
        return
    trigger_id = body["trigger_id"]
    action = body["actions"][0]
    try:
        payload = decode_payload(action["value"])
    except PayloadError:
        logger.warning("create button: rejected tampered/expired payload")
        return

    team = _resolve_team(payload["team_id"])
    if not team or not team.is_active:
        return

    payload = {**payload, "prompt_ts": _body_prompt_ts(body)}
    if _route_changed(team, payload):
        _notify_author_failure(client, {
            **payload, "resolution_workflow": True, "requested_by": (body.get("user") or {}).get("id"),
        }, _route_changed_message())
        return
    if team.resolution_workflow:
        payload = open_draft(payload, (body.get("user") or {}).get("id") or payload["author"])
    modal_metadata = encode_payload(payload)

    paths = list(team.intake_paths.filter(is_active=True).order_by("sort_order", "name"))
    view = (
        intake_wizard.build_path_step(paths, modal_metadata, resolution_workflow=team.resolution_workflow)
        if paths
        else _build_request_modal_view(team, payload, modal_metadata, back_action_id=None)
    )
    if team.resolution_workflow and len(paths) == 1:
        path = paths[0]
        zones = _active_path_zones(team, path)
        if has_direct_outcome(path) and needs_request(path.outcome_type) and not zones:
            routed = {**payload, "intake_path_id": path.id, "path_outcome_direct": True}
            view = _build_request_modal_view(
                team, routed, encode_payload(routed), direct_path=path, preselect_urgent=path.is_urgent_flow
            )
        elif len(zones) == 1 and needs_request(zones[0].outcome_type):
            routed = {**payload, "intake_path_id": path.id, "locked_zone_id": zones[0].id}
            view = _build_request_modal_view(
                team,
                routed,
                encode_payload(routed),
                preselected_zone=zones[0],
                preselect_urgent=path.is_urgent_flow,
                department_options=_department_options(zones[0]),
            )

    try:
        client.views_open(trigger_id=trigger_id, view=view)
    except SlackApiError as exc:
        logger.warning("views.open failed: %s", exc.response.get("error"))


def handle_cancel_button(ack: Ack, body: dict, client: WebClient) -> None:
    ack()
    try:
        payload = decode_payload(body["actions"][0]["value"])
    except (PayloadError, IndexError, KeyError):
        return

    acting_user = (body.get("user") or {}).get("id") or ""
    if acting_user != payload.get("author"):
        try:
            client.chat_postEphemeral(
                channel=payload.get("channel", ""),
                user=acting_user,
                text=_("Only the person who called the bot can dismiss this."),
            )
        except SlackApiError as exc:
            logger.debug("cancel refusal notice failed: %s", exc.response.get("error"))
        from core.services.log_redact import pseudonymize

        logger.info(
            "create-prompt dismiss refused (not the author) ch=%s user=%s",
            payload.get("channel", ""), pseudonymize(acting_user),
        )
        return

    prompt_ts = _body_prompt_ts(body)
    if payload.get("resolution_workflow") and prompt_ts and Request.objects.filter(
        source_channel_id=payload.get("channel"), source_status_ts=prompt_ts, resolution_workflow=True,
    ).exists():
        # The invitation has become the author's status and return button.
        return
    if ephemeral.delete_prompt_message(client, payload.get("channel", ""), prompt_ts):
        from core.services.log_redact import pseudonymize

        logger.info(
            "create-prompt dismissed by author ch=%s ts=%s user=%s",
            payload.get("channel", ""), prompt_ts, pseudonymize(acting_user),
        )


@retriable_db(label="create_request.lookup_intake_path")
def _lookup_intake_path(team: Team, selected_option: dict | None) -> IntakePath | None:
    if not selected_option:
        return None
    try:
        path_id = int(selected_option["value"])
    except (KeyError, TypeError, ValueError):
        return None
    return IntakePath.objects.filter(pk=path_id, team=team, is_active=True).first()


@retriable_db(label="create_request.active_path_zones")
def _active_path_zones(team: Team, path: IntakePath) -> list[Zone]:
    return list(
        Zone.objects.filter(team=team, intake_path=path, is_active=True, parent__isnull=True)
        .select_related("template", "duty_calendar")
        .order_by("sort_order", "name")
    )


@retriable_db(label="create_request.lookup_path_zone")
def _lookup_path_zone(team: Team, path: IntakePath, selected_option: dict | None) -> Zone | None:
    if not selected_option:
        return None
    try:
        zone_id = int(selected_option["value"])
    except (KeyError, TypeError, ValueError):
        return None
    return (
        Zone.objects.filter(
            pk=zone_id, team=team, intake_path=path, is_active=True, parent__isnull=True
        )
        .select_related("template", "duty_calendar")
        .first()
    )


@retriable_db(label="create_request.lookup_submit_intake_path")
def _lookup_submit_intake_path(team: Team, intake_path_id: int | None) -> IntakePath | None:
    if intake_path_id is None:
        return None
    return IntakePath.objects.filter(pk=intake_path_id, team=team, is_active=True).first()


def _wizard_root_payload(payload: dict) -> dict:
    root = dict(payload)
    for key in ("intake_path_id", "locked_zone_id", "path_outcome_direct", "unsure"):
        root.pop(key, None)
    return root


def _draft_payload_from_view(view: dict, payload: dict) -> dict:
    values = (view.get("state") or {}).get("values") or {}
    details = values.get(CREATE_DETAILS_BLOCK, {}).get(CREATE_DETAILS_ACTION, {}).get("value")
    if payload.get("resolution_workflow"):
        data = recall(payload)
        if details is not None:
            data["addition"] = escape_slack_text(details)
        return {**payload, "intake_ref": remember(data, payload.get("intake_ref", ""))}
    tail = escape_slack_text(details) if details else payload.get("tail", "")
    return _cap_tail({**payload, "tail": tail}, budget=_METADATA_TOKEN_BUDGET)


def _update_modal(client: WebClient, view_id: str, view: dict) -> None:
    try:
        client.views_update(view_id=view_id, view=view)
    except SlackApiError as exc:
        logger.warning("modal back: views.update failed: %s", exc.response.get("error"))


def handle_modal_back(ack: Ack, body: dict, client: WebClient) -> None:
    ack()
    view = body.get("view") or {}
    view_id = view.get("id")
    action = (body.get("actions") or [{}])[0]
    action_id = action.get("action_id")

    try:
        payload = decode_payload(view["private_metadata"])
    except Exception:
        return

    if action_id == INTAKE_PATH_BACK_ACTION:
        return

    if not view_id:
        return

    team = _resolve_team(payload["team_id"])
    if not team or not team.is_active:
        return

    if _route_changed(team, payload):
        _notify_author_failure(client, {**payload, "resolution_workflow": True}, _route_changed_message())
        return

    if action_id == INTAKE_ZONE_BACK_ACTION:
        paths = list(team.intake_paths.filter(is_active=True).order_by("sort_order", "name"))
        if not paths:
            return
        _update_modal(
            client,
            view_id,
            intake_wizard.build_path_step(
                paths, encode_payload(_wizard_root_payload(payload)), resolution_workflow=team.resolution_workflow
            ),
        )
        return

    if action_id != CREATE_MODAL_BACK_ACTION:
        return

    try:
        draft_payload = _draft_payload_from_view(view, payload)
    except Exception:
        logger.warning("modal back: draft could not be saved; keeping current view")
        _notify_author_failure(client, payload, _(
            "Could not save the draft. Your text is still in the form; try Back again."
        ))
        return
    if team.resolution_workflow and payload.get("unsure"):
        paths = list(team.intake_paths.filter(is_active=True).order_by("sort_order", "name"))
        if paths:
            _update_modal(
                client,
                view_id,
                intake_wizard.build_path_step(
                    paths,
                    encode_payload(_wizard_root_payload(draft_payload)),
                    resolution_workflow=True,
                ),
            )
        return
    if payload.get("path_outcome_direct"):
        paths = list(team.intake_paths.filter(is_active=True).order_by("sort_order", "name"))
        if not paths:
            return
        _update_modal(
            client,
            view_id,
            intake_wizard.build_path_step(
                paths, encode_payload(_wizard_root_payload(draft_payload)), resolution_workflow=team.resolution_workflow
            ),
        )
        return

    intake_path = _lookup_submit_intake_path(team, payload.get("intake_path_id"))
    if intake_path is None:
        return

    zones = _active_path_zones(team, intake_path)
    if payload.get("locked_zone_id") and len(zones) > 1:
        _update_modal(
            client,
            view_id,
            intake_wizard.build_zone_step(
                intake_path,
                zones,
                encode_payload({**_wizard_root_payload(draft_payload), "intake_path_id": intake_path.id}),
                resolution_workflow=team.resolution_workflow,
            ),
        )
        return

    paths = list(team.intake_paths.filter(is_active=True).order_by("sort_order", "name"))
    if not paths:
        return
    _update_modal(
        client,
        view_id,
        intake_wizard.build_path_step(
            paths, encode_payload(_wizard_root_payload(draft_payload)), resolution_workflow=team.resolution_workflow
        ),
    )


def handle_intake_path_submit(ack: Ack, body: dict, view: dict, client: WebClient) -> None:
    try:
        payload = decode_payload(view["private_metadata"])
    except PayloadError:
        ack(
            response_action="errors",
            errors={INTAKE_PATH_BLOCK: _("Session expired. Start over via the trigger.")},
        )
        return

    team = _resolve_team(payload["team_id"])
    if not team or not team.is_active:
        ack(
            response_action="errors",
            errors={INTAKE_PATH_BLOCK: _("Team removed or disabled. Try again.")},
        )
        return

    if _route_changed(team, payload):
        ack(response_action="errors", errors={INTAKE_PATH_BLOCK: _route_changed_message()})
        return

    values = view["state"]["values"]
    selected_option = values.get(INTAKE_PATH_BLOCK, {}).get(INTAKE_PATH_ACTION, {}).get("selected_option")
    if team.resolution_workflow and selected_option and selected_option.get("value") == "unsure":
        routed = {**_wizard_root_payload(payload), "unsure": True}
        ack(
            response_action="update",
            view=_build_request_modal_view(
                team,
                routed,
                encode_payload(routed),
                back_action_id=CREATE_MODAL_BACK_ACTION,
            ),
        )
        return
    path = _lookup_intake_path(team, selected_option)
    if path is None:
        ack(response_action="errors", errors={INTAKE_PATH_BLOCK: _("Choose an option.")})
        return

    zones = _active_path_zones(team, path)
    if not zones and not has_direct_outcome(path):
        ack(
            response_action="errors",
            errors={
                INTAKE_PATH_BLOCK: _("This path has no domains yet. Contact your administrator."),
            },
        )
        return

    next_payload = {**payload, "intake_path_id": path.id}
    if has_direct_outcome(path):
        if zones:
            ack(
                response_action="errors",
                errors={
                    INTAKE_PATH_BLOCK: _(
                        "This request type has both a direct outcome and domains "
                        "set at the same time. Ask the admin to keep only one."
                    ),
                },
            )
            return
        if needs_request(path.outcome_type):
            locked_metadata = encode_payload({**next_payload, "path_outcome_direct": True})
            ack(
                response_action="update",
                view=_build_request_modal_view(
                    team,
                    next_payload,
                    locked_metadata,
                    direct_path=path,
                    preselect_urgent=path.is_urgent_flow,
                ),
            )
            return
        ack()
        _send_instant_outcome(client, team, payload, path, None, view_id=view.get("id", ""))
        return

    if len(zones) == 1:
        _submit_for_zone(ack, client, team, next_payload, path, zones[0], view_id=view.get("id", ""))
        return

    ack(
        response_action="update",
        view=intake_wizard.build_zone_step(
            path, zones, encode_payload(next_payload), resolution_workflow=team.resolution_workflow
        ),
    )


def handle_intake_zone_submit(ack: Ack, body: dict, view: dict, client: WebClient) -> None:
    try:
        payload = decode_payload(view["private_metadata"])
    except PayloadError:
        ack(
            response_action="errors",
            errors={INTAKE_ZONE_BLOCK: _("Session expired. Start over via the trigger.")},
        )
        return

    team = _resolve_team(payload["team_id"])
    if not team or not team.is_active:
        ack(
            response_action="errors",
            errors={INTAKE_ZONE_BLOCK: _("Team removed or disabled. Try again.")},
        )
        return

    if _route_changed(team, payload):
        ack(response_action="errors", errors={INTAKE_ZONE_BLOCK: _route_changed_message()})
        return

    intake_path_id = payload.get("intake_path_id")
    path = _lookup_submit_intake_path(team, intake_path_id)
    if path is None:
        ack(
            response_action="errors",
            errors={INTAKE_ZONE_BLOCK: _("Path unavailable. Start over via the trigger.")},
        )
        return

    values = view["state"]["values"]
    selected_option = (
        values.get(INTAKE_ZONE_BLOCK, {}).get(INTAKE_ZONE_ACTION, {}).get("selected_option")
    )
    zone = _lookup_path_zone(team, path, selected_option)
    if zone is None:
        ack(response_action="errors", errors={INTAKE_ZONE_BLOCK: _("Choose an option.")})
        return

    _submit_for_zone(ack, client, team, payload, path, zone, view_id=view.get("id", ""))


@retriable_db(label="create_request.department_options")
def _department_options(zone: Zone) -> list[dict[str, Any]] | None:
    children = list(zone.children.filter(is_active=True).order_by("sort_order", "name"))
    if not children:
        return None
    return [{"id": c.id, "label": c.name} for c in children]


def _submit_for_zone(
    ack: Ack,
    client: WebClient,
    team: Team,
    payload: dict,
    path: IntakePath,
    zone: Zone,
    *,
    view_id: str = "",
) -> None:
    """A destination can end intake immediately or open the request form."""
    if needs_request(zone.outcome_type):
        locked_metadata = encode_payload({**payload, "locked_zone_id": zone.id})
        ack(
            response_action="update",
            view=_build_request_modal_view(
                team,
                payload,
                locked_metadata,
                preselected_zone=zone,
                preselect_urgent=path.is_urgent_flow,
                department_options=_department_options(zone),
            ),
        )
        return

    ack()
    _send_instant_outcome(client, team, payload, path, zone, view_id=view_id)


def _resolve_duty_mention(team: Team, source: Zone | IntakePath) -> str:
    """Use the same saved schedule as the request card. Never call Google for a ping."""
    role = source.duty_role or "default"
    try:
        zone = source if isinstance(source, Zone) else None
        path = source if isinstance(source, IntakePath) else source.intake_path
        calendar = _resolve_routed_calendar(team, zone, path)
        if calendar and calendar.shared_role:
            return " ".join(format_duty_mention(m.slack_user_id) for m in shift_recipients(calendar, role))
        duty_user_id = get_roster_duty(team, role)
    except Exception as exc:
        logger.warning("intake duty roster lookup failed for team=%s role=%s: %s", team.trigger, role, exc)
        duty_user_id = None
    return format_duty_mention(duty_user_id)


@retriable_db(label="create_request.intake_outcome_log")
def _create_intake_outcome_log(
    *,
    team: Team,
    path: IntakePath,
    zone: Zone | None,
    outcome_owner: Zone | IntakePath,
    author: str,
    payload: dict,
) -> None:
    """Keep the database retry separate from the Slack post."""
    IntakeOutcomeLog.objects.create(
        team=team,
        intake_path=path,
        zone=zone,
        outcome_type=outcome_owner.outcome_type,
        slack_user_id=author,
        source_channel_id=payload.get("channel", ""),
        message_ts=payload.get("invocation_ts", ""),
    )


def _send_instant_outcome(
    client: WebClient,
    team: Team,
    payload: dict,
    path: IntakePath,
    zone: Zone | None,
    *,
    view_id: str = "",
) -> None:
    """Claim the outcome before sending a link, suggestion or on-call mention."""
    author = payload.get("author", "")
    outcome_owner: Zone | IntakePath = zone if zone is not None else path
    if outcome_owner.outcome_type == ZoneOutcomeType.DUTY_PING:
        submission = view_id or payload.get("prompt_ts") or payload["invocation_ts"]
        key = f"intake-ping:{team.pk}:{path.pk}:{zone.pk if zone else 0}:{payload['channel']}:{submission}"
        if not mark_processed(key):
            return
    try:
        _create_intake_outcome_log(
            team=team,
            path=path,
            zone=zone,
            outcome_owner=outcome_owner,
            author=author,
            payload=payload,
        )
    except Exception as exc:
        logger.warning(
            "intake outcome log write failed for team=%s zone=%s: %s",
            team.trigger,
            zone.id if zone is not None else f"path:{path.id}",
            exc,
        )

    outcome = resolve_outcome(outcome_owner)
    duty_mention = _resolve_duty_mention(team, outcome_owner)
    display_name = fetch_user_display_name(client, author) if author else ""
    user_link = format_slack_user_profile_link(author, display_name)

    reply = instant_reply(
        outcome, duty_mention=duty_mention, user=user_link, resolution_workflow=team.resolution_workflow,
    )
    text = reply.text
    if reply.notification:
        try:
            response = single_attempt(client).chat_postMessage(
                channel=payload["channel"], thread_ts=payload["thread_ts"],
                text=reply.notification, unfurl_links=False, unfurl_media=False,
            )
            if not confirmed_message_ts(response, payload["channel"]):
                raise ValueError("missing notification receipt")
        except (SlackApiError, SlackRequestError, OSError, ValueError) as exc:
            logger.warning("duty notification unconfirmed team=%s error=%s", team.pk, type(exc).__name__)
            text = _("We could not confirm the notification. Contact the team directly before trying again.")
    if team.resolution_workflow:
        blocks = ephemeral.build_create_prompt(
            team.trigger, _wizard_root_payload(payload), prefix=get_trigger_prefix(team)
        )
        blocks[0]["text"]["text"] = text
        blocks[1]["elements"] = [blocks[1]["elements"][0]]
        blocks[1]["elements"][0]["text"]["text"] = _("Choose another topic")
        _replace_prompt(client, payload, text, blocks)
        return
    _replace_prompt(client, payload, text)


def handle_create_submit(ack: Ack, body: dict, view: dict, client: WebClient) -> None:
    values = view["state"]["values"]
    try:
        payload = decode_payload(view["private_metadata"])
    except PayloadError:
        ack(
            response_action="errors",
            errors={CREATE_DETAILS_BLOCK: _("Session expired. Start over via the trigger.")},
        )
        return

    # Downtime/storm-mode kill switch. This is the final request-creating
    # submit (Request + mirror into internal) — gate it BEFORE any work, so
    # the modal doesn't close by inertia; the author sees the downtime text
    # right in the field (same trick as "command disabled" below).
    if get_downtime_mode():
        ack(
            response_action="errors",
            errors={CREATE_DETAILS_BLOCK: get_downtime_message()},
        )
        return

    zone_id = None
    zone_value = values.get(CREATE_ZONE_BLOCK, {}).get(CREATE_ZONE_ACTION, {}).get("selected_option")
    if zone_value:
        try:
            zone_id = int(zone_value["value"])
        except (ValueError, TypeError):
            zone_id = None

    details = (values.get(CREATE_DETAILS_BLOCK, {}).get(CREATE_DETAILS_ACTION, {}).get("value") or "").strip()

    urgent_opts = values.get(CREATE_URGENT_BLOCK, {}).get(CREATE_URGENT_ACTION, {}).get("selected_options") or []
    urgency = RequestUrgency.URGENT if urgent_opts else RequestUrgency.NORMAL

    team = _resolve_team(payload["team_id"])
    if not team or not team.is_active:
        ack(
            response_action="errors",
            errors={
                CREATE_DETAILS_BLOCK: _("Team removed or disabled. Try again."),
            },
        )
        return

    if _route_changed(team, payload):
        ack(response_action="errors", errors={CREATE_DETAILS_BLOCK: _route_changed_message()})
        return

    # A form with no routing tree has no department selector.
    if team.resolution_workflow and not recall(payload).get("question") and not details:
        ack(response_action="errors", errors={CREATE_DETAILS_BLOCK: _("Write what you need from the team.")})
        return

    if team.resolution_workflow and payload.get("unsure"):
        zone_id = None
    elif team.resolution_workflow and payload.get("locked_zone_id"):
        locked_zone = _get_zone(payload["locked_zone_id"], team)
        if (not locked_zone or locked_zone.outcome_type != ZoneOutcomeType.MIRROR
                or locked_zone.intake_path_id != payload.get("intake_path_id")):
            ack(response_action="errors", errors={
                CREATE_DETAILS_BLOCK: _("The topic is no longer available. Choose another topic."),
            })
            return
        zone_id = locked_zone.pk

    department_id: int | None = None
    if zone_id is not None and CREATE_OTDEL_BLOCK in values:
        domain_zone = _get_zone(zone_id, team)
        department_options = _department_options(domain_zone) if domain_zone else None
        if department_options is not None:
            dept_value = values.get(CREATE_OTDEL_BLOCK, {}).get(CREATE_OTDEL_ACTION, {}).get("selected_option")
            try:
                department_id = int(dept_value["value"]) if dept_value else None
            except (KeyError, TypeError, ValueError):
                department_id = None
            valid_ids = {o["id"] for o in department_options}
            if department_id is None or department_id not in valid_ids:
                ack(
                    response_action="errors",
                    errors={CREATE_OTDEL_BLOCK: _("Choose a department.")},
                )
                return

    direct_path_outcome = bool(payload.get("path_outcome_direct"))
    direct_path = _lookup_submit_intake_path(team, payload.get("intake_path_id")) if direct_path_outcome else None
    if direct_path_outcome and (direct_path is None or direct_path.outcome_type != ZoneOutcomeType.MIRROR):
        ack(
            response_action="errors",
            errors={
                CREATE_DETAILS_BLOCK: _("The request type has already changed or become unavailable. Start over."),
            },
        )
        return

    if active_routes(payload["channel"], payload["thread_ts"]).exists():
        ack(
            response_action="errors",
            errors={
                CREATE_DETAILS_BLOCK: other_route_message(),
            },
        )
        return

    ack()

    # New questions use Slack wire text consistently: the modal is plain text,
    # while fallback tail and root edits already come from Slack messages.
    question_text = (
        escape_slack_text(details) if details else payload.get("tail") or _("(no description — see the source thread)")
    )
    if team.resolution_workflow:
        data = recall(payload)
        payload = {
            **payload,
            "question_addition": escape_slack_text(details),
            "share_source_context": data.get("share_source_context", False),
            "author": (data.get("author") if data.get("question") else payload.get("requested_by"))
            or payload["author"],
        }
        question_text = data.get("question", "")
    _process_create(
        client,
        team,
        payload,
        zone_id,
        urgency,
        question_text,
        intake_path_id=direct_path.id if direct_path is not None else payload.get("intake_path_id"),
        direct_path_outcome=direct_path_outcome,
        department_id=department_id,
    )


@retriable_db(label="create_request.request_create")
def _create_request_row(
    *,
    team: Team,
    zone: Zone | None,
    intake_path: IntakePath | None,
    payload: dict,
    urgency: str,
    author_profile: SlackAuthorProfile,
    duty_user_id: str | None,
    duty_user_name: str,
    question_text: str,
    sla_deadline: datetime | None,
    routed_calendar: DutyCalendar | None,
    duty_role: str = "default",
    single_channel: bool = False,
) -> Request:
    with transaction.atomic():
        # The destination may change while we look up the profile and duty officer.
        Team.objects.select_for_update().only("pk").get(
            pk=team.pk, is_active=True, resolution_workflow=team.resolution_workflow,
            internal_channel_id=team.internal_channel_id,
        )
        additional_ids: list[str] = []
        if routed_calendar is not None:
            # Do not deliver to an old source if it was edited during the Slack profile lookup.
            calendar = DutyCalendar.objects.select_for_update().get(
                pk=routed_calendar.pk, team=team, is_active=True, calendar_id=routed_calendar.calendar_id,
                shared_role=routed_calendar.shared_role,
            )
            if calendar.shared_role:
                # Read once under the same team lock as synchronization. No network calls here.
                members = shift_recipients(calendar, duty_role)
                duty_user_id = members[0].slack_user_id if members else ""
                duty_user_name = members[0].display_name[:128] if members else ""
                additional_ids = [member.slack_user_id for member in members[1:]]
        reserve_threads((payload["channel"], payload["thread_ts"]))
        req = Request.objects.create(
            team=team,
            zone=zone,
            intake_path=intake_path,
            source_channel_id=payload["channel"],
            source_root_ts=payload["thread_ts"],
            source_invocation_ts=payload["invocation_ts"],
            urgency=urgency,
            status=RequestStatus.OPEN,
            author_user_id=payload["author"],
            author_name=author_profile.name,
            author_department=author_profile.department,
            duty_user_id=duty_user_id or "",
            additional_duty_user_ids=additional_ids,
            duty_user_name=duty_user_name,
            question_text=question_text,
            sla_deadline=sla_deadline,
            last_activity_at=timezone.now(),
            routed_calendar=routed_calendar,
            single_channel=single_channel,
            resolution_workflow=team.resolution_workflow,
            internal_channel_id=team.internal_channel_id,
            source_status_ts=payload.get("prompt_ts", ""),
            requested_by_user_id=payload.get("requested_by") or payload["author"],
            question_addition=payload.get("question_addition", ""),
            share_source_context=payload.get("share_source_context", not team.resolution_workflow),
            assignee_user_id=(duty_user_id or "") if team.resolution_workflow else "",
        )
        from core.services.request_episodes import open_initial_episode

        open_initial_episode(req)
        return req


def _process_create(
    client: WebClient,
    team: Team,
    payload: dict,
    zone_id: int | None,
    urgency: str,
    question_text: str,
    *,
    intake_path_id: int | None = None,
    direct_path_outcome: bool = False,
    department_id: int | None = None,
) -> None:
    """Do slow work after acknowledging Slack's submission."""
    if team.resolution_workflow and question_text:
        refreshed = prepare(client, team, {
            "channel": payload["channel"], "thread_ts": payload["thread_ts"],
            "ts": payload["invocation_ts"], "user": payload.get("requested_by") or payload["author"],
        }, fetch_root=True)
        context = recall(refreshed)
        context["addition"] = payload.get("question_addition", "")
        context["draft_owner"] = payload.get("requested_by") or payload["author"]
        try:
            remember(context, payload.get("intake_ref", ""))
        except Exception:
            logger.warning("intake refreshed draft could not be cached")
        if (
            payload["channel"] != team.internal_channel_id and context.get("question")
            and (context["question"] != question_text or context.get("author") != payload["author"])
        ):
            _notify_author_failure(client, payload, _(
                "The original message changed. Nothing was sent. Reopen the form to review the new text."
            ))
            return
        question_text = context.get("question", "")
        payload = {**payload, "share_source_context": context.get("share_source_context", False),
                   "author": ((context.get("author") if question_text else payload.get("requested_by"))
                              or payload["author"])}
        if not question_text and not payload.get("question_addition"):
            _notify_author_failure(client, payload, _(
                "The original question is unavailable. Open the form again and write the question you want to send."
            ))
            return
    zone = _get_zone(zone_id, team) if zone_id else None
    intake_path = zone.intake_path if zone is not None else None
    if direct_path_outcome:
        intake_path = _lookup_submit_intake_path(team, intake_path_id)

    # Which duty calendar to use: the direct model is that a domain (zone)
    # has its own calendar; if the zone doesn't have one (or the request has
    # no zone), fall back to the team's main calendar. We record the
    # resolved calendar as an FK for analytics; the duty officer is looked
    # up in that calendar specifically.
    routed_calendar = _resolve_routed_calendar(team, zone, intake_path)
    route_calendar_gid = routed_calendar.calendar_id if routed_calendar else None

    department = None
    # A selected department resolves the duty officer by its own role,
    # rather than the domain's role (`handle_create_submit` already checked
    # that the selection is required and valid for domains with active
    # departments). The department is re-read here (the object from the
    # pre-ack check isn't reused — same pattern as `zone` above: a fresh
    # read after ack).
    if department_id is not None and zone is not None:
        department = (
            Zone.objects.filter(pk=department_id, parent=zone, is_active=True).select_related("duty_calendar").first()
        )
    duty_role = request_duty_role(intake_path, zone, department)

    def _resolve_duty_chain() -> tuple[str | None, str]:
        if routed_calendar and routed_calendar.shared_role:
            return None, ""  # Local intervals are resolved at the moment we claim the request.
        d_user_id = _resolve_duty_best_effort(team, client, route_calendar_gid, duty_role)
        d_user_name = fetch_user_display_name(client, d_user_id) if d_user_id else ""
        return d_user_id, d_user_name

    # Django's request cleanup does not run for connections opened by pool threads.
    def _threaded(fn, *args):  # type: ignore[no-untyped-def]
        try:
            return fn(*args)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        duty_future = pool.submit(_threaded, _resolve_duty_chain)
        author_future = pool.submit(_threaded, fetch_author_profile, client, payload["author"])
        duty_user_id, duty_user_name = duty_future.result()
        author_profile = author_future.result()

    try:
        sla_deadline = compute_sla_deadline(urgency, team=team, now=timezone.now())
    except (ValueError, RuntimeError) as exc:
        logger.error("SLA compute failed for team=%s: %s", team.trigger, exc)
        _notify_author_failure(client, payload, _(
            "No request was created. Ask the team to check its deadlines and working hours."
        ), private=True)
        return

    single_channel = payload["channel"] == team.internal_channel_id

    try:
        req = _create_request_row(
            team=team,
            zone=zone,
            intake_path=intake_path,
            payload=payload,
            urgency=urgency,
            author_profile=author_profile,
            duty_user_id=duty_user_id,
            duty_user_name=duty_user_name,
            question_text=question_text,
            sla_deadline=sla_deadline,
            routed_calendar=routed_calendar,
            duty_role=duty_role,
            single_channel=single_channel,
        )
    except (Team.DoesNotExist, DutyCalendar.DoesNotExist):
        _notify_author_failure(client, payload, _route_changed_message(), private=True)
        return
    except (IntegrityError, ThreadInUse) as exc:
        if isinstance(exc, IntegrityError) and not active_routes(payload["channel"], payload["thread_ts"]).exists():
            raise
        logger.info("duplicate request race for team=%s thread=%s", team.trigger, payload.get("thread_ts"))
        _notify_author_failure(client, payload, other_route_message())
        return

    card_thread_ts = req.source_root_ts if single_channel else None
    try:
        resp = single_attempt(client).chat_postMessage(
            channel=req.team_channel_id,
            thread_ts=card_thread_ts,
            text=_("New request #%(id)s from %(author)s")
            % {
                "id": req.id,
                "author": format_slack_user_profile_link(req.author_user_id, req.author_name),
            },
            blocks=(
                internal_post.build(req, notify_duty=True) if req.resolution_workflow else internal_post.build(req)
            ),
            unfurl_links=False,
            unfurl_media=False,
            metadata=delivery_metadata(req),
        )
    except (SlackApiError, SlackRequestError, TimeoutError, OSError) as exc:
        err = exc.response.get("error") if isinstance(exc, SlackApiError) and exc.response else type(exc).__name__
        _log_internal_post_failure(req, team, err)
        if isinstance(exc, SlackApiError) and definite_rejection(exc):
            notify_delivery_failure(client, req, err, kind="create_internal")
            Request.objects.filter(pk=req.pk, internal_thread_ts="").delete()
            _notify_author_failure(client, payload, _("Failed to post to the internal channel. Notify the admin."))
        else:
            _unconfirmed_card(client, payload, req, err)
        return

    ts = confirmed_message_ts(resp, req.team_channel_id)
    if not ts:
        _unconfirmed_card(client, payload, req, "missing_message_timestamp")
        return

    try:
        if not _persist_internal_thread_ts(req, ts):
            return  # A concurrent verification already acknowledged this card.
    except Exception:
        logger.exception("failed to persist internal_thread_ts for request #%s", req.id)
        _unconfirmed_card(client, payload, req, "card_receipt_not_saved")
        return

    _complete_publication(client, payload, req)


def _complete_publication(client: WebClient, payload: dict, req: Request) -> None:
    """Only the first writer of the receipt completes the original prompt."""
    team, single_channel, duty_user_id = req.team, req.single_channel, req.duty_user_id
    # This record connects the original Slack timestamp with the new request ID.
    from core.services.log_redact import pseudonymize

    logger.info(
        "request #%s created team=%s source=%s/%s internal=%s/%s urgency=%s sla_deadline=%s duty=%s single_channel=%s",
        req.id,
        team.trigger,
        req.source_channel_id,
        req.source_root_ts,
        req.team_channel_id,
        req.internal_thread_ts,
        req.urgency,
        req.sla_deadline.isoformat() if req.sla_deadline else "—",
        pseudonymize(req.duty_user_id) if req.duty_user_id else "—",
        single_channel,
    )

    sync_internal_card_reactions(client, req)

    if duty_user_id and not req.resolution_workflow:
        try:
            mentions = " ".join(format_duty_mention(uid) for uid in [duty_user_id, *req.additional_duty_user_ids])
            single_attempt(client).chat_postMessage(
                channel=req.team_channel_id,
                thread_ts=req.team_thread_ts,
                text=f":eyes: {mentions}, #{req.id}.",
                unfurl_links=False,
                unfurl_media=False,
            )
        except (SlackApiError, SlackRequestError, OSError) as exc:
            logger.warning("duty ping failed request=%s kind=%s", req.pk, type(exc).__name__)

    try:
        client.reactions_add(
            channel=payload["channel"],
            name="inbox_tray",
            timestamp=payload["invocation_ts"],
        )
    except (SlackApiError, SlackRequestError, OSError) as exc:
        if not isinstance(exc, SlackApiError) or exc.response.get("error") != "already_reacted":
            logger.debug("reaction failed request=%s kind=%s", req.pk, type(exc).__name__)

    _finalize_prompt(client, payload, req, team)


@retriable_db(label="create_request.persist_internal_thread_ts")
@transaction.atomic
def _persist_internal_thread_ts(req: Request, ts: str) -> bool:
    """Only one of the initial acknowledgement and a concurrent lookup may finish the prompt."""
    pending = Request.objects.filter(pk=req.pk, internal_thread_ts="")
    current = pending.select_for_update().only("internal_channel_id", "status").first()
    if current is None:
        return False
    if current.status in ACTIVE:
        reserve_threads((current.internal_channel_id, ts), owner_id=current.pk)
    marker = timezone.now() if req.resolution_workflow else None
    saved = pending.update(
        internal_thread_ts=ts, card_refresh_at=marker,
    )
    if saved:
        req.internal_thread_ts = ts
        req.card_refresh_at = marker
    return bool(saved)


def _unconfirmed_card(client: WebClient, payload: dict, req: Request, reason: str) -> None:
    notify_delivery_failure(client, req, reason, kind="create_internal")
    _notify_author_failure(client, payload, _(
        "Delivery of request #%(id)s is unconfirmed. Call the bot again in this thread to check. "
        "Do not submit another request."
    ) % {"id": req.pk}, private=True)


def _log_internal_post_failure(req: Request, team: Team, err: str) -> None:
    logger.error(
        "post to internal failed for #%s: %s (team=%s internal_channel=%s "
        "source_channel=%s source_ts=%s)",
        req.id, err, team.trigger, team.internal_channel_id,
        req.source_channel_id, req.source_root_ts,
    )


def _finalize_prompt(client: WebClient, payload: dict, req: Request, team: Team) -> None:
    if req.resolution_workflow:
        from core.services.internal_card_status import card_fallback_text
        from core.services.resolution import finish_card_refresh

        # This initial acknowledgement owns only the marker stored with the post's timestamp.
        if not Request.objects.filter(pk=req.pk, card_refresh_at=req.card_refresh_at).exists():
            return
        try:
            if req.single_channel:
                ok = ephemeral.cleanup_shared_prompt(client, req)
            else:
                ok = ephemeral.update_prompt_message(
                    client, req.source_channel_id, req.source_status_ts, text=card_fallback_text(req),
                    blocks=internal_post.build_source_status(req),
                )
        except (SlackRequestError, OSError) as exc:
            logger.warning("initial status update failed request=%s kind=%s", req.pk, type(exc).__name__)
            ok = False
        finish_card_refresh(req, ok)
        if not ok:
            notify_delivery_failure(client, req, "status_update_failed", kind="create_source_status")
        return
    text, blocks = ephemeral.build_request_created(req, prefix=get_trigger_prefix(team))
    _replace_prompt(client, payload, text, blocks)


def _resolve_routed_calendar(
    team: Team, zone: Zone | None, intake_path: IntakePath | None = None
) -> DutyCalendar | None:
    """Use the route's calendar when set, otherwise the team's primary calendar."""
    if zone is not None and zone.duty_calendar_id is not None:
        cal = zone.duty_calendar
        if cal is not None and cal.is_active and cal.team_id == team.id:
            return cal
    if intake_path is not None and intake_path.duty_calendar_id is not None:
        cal = intake_path.duty_calendar
        if cal is not None and cal.is_active and cal.team_id == team.id:
            return cal
    return DutyCalendar.objects.filter(
        team=team, is_default=True, is_active=True
    ).first()


def _resolve_duty_best_effort(
    team: Team,
    client: WebClient,
    calendar_gid: str | None = None,
    role: str = "default",
) -> str | None:
    try:
        roster_duty = get_roster_duty(team, role)
        if roster_duty:
            return roster_duty
    except Exception as exc:
        logger.warning("duty roster lookup failed: %s", exc)

    try:
        from core.services.duty.google_calendar import build_default

        provider = build_default(client)
        return provider.get_current_duty(team, calendar_gid, role=role)
    except Exception as exc:
        logger.warning("duty lookup failed: %s", exc)
        return None


def _notify_author_failure(client: WebClient, payload: dict, text: str, *, private: bool = False) -> None:
    if private or payload.get("resolution_workflow"):
        try:
            client.chat_postEphemeral(
                channel=payload["channel"],
                user=payload.get("requested_by") or payload["author"],
                thread_ts=payload.get("thread_ts"),
                text=f":x: {text}",
            )
        except (SlackApiError, SlackRequestError, OSError) as exc:
            logger.warning("intake failure feedback failed: %s", type(exc).__name__)
        return
    _replace_prompt(client, payload, f":x: {text}")
