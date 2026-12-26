"""Bind Slack events, interactions and views to their handlers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from core.slack_app import App
from core.slack_diagnostics import diagnosed

from bolt import constants
from bolt.handlers import answer, create_request, edits, mirror, resolution, trigger_message
from core.services.i18n import localized


def _observed(handler: Callable[..., Any]) -> Callable[..., Any]:
    return diagnosed(localized(handler))


def register(app: App) -> None:
    # Restore the previous language when the handler returns to the thread pool.
    @app.event("message")
    @_observed
    def _on_message(event, ack, client, body=None):
        ack()
        subtype = event.get("subtype")
        if subtype == "message_changed":
            edits.handle_message_changed(event, client)
            return
        if subtype == "message_deleted":
            edits.handle_message_deleted(event, client)
            return
        was_trigger = trigger_message.handle_message(event, client)
        if not was_trigger:
            mirror.handle_possible_mirror(event, client)

    @app.event("app_mention")
    @_observed
    def _on_mention(event, ack, client, body=None):
        ack()
        trigger_message.handle_mention(event, client)

    # --- create request flow ----------------------------------------------
    app.action(constants.CREATE_REQUEST_BUTTON)(_observed(create_request.handle_create_button))
    app.action(constants.CANCEL_REQUEST_BUTTON)(_observed(create_request.handle_cancel_button))
    app.action(constants.CREATE_MODAL_BACK_ACTION)(_observed(create_request.handle_modal_back))
    app.action(constants.INTAKE_PATH_BACK_ACTION)(_observed(create_request.handle_modal_back))
    app.action(constants.INTAKE_ZONE_BACK_ACTION)(_observed(create_request.handle_modal_back))
    app.view(constants.CREATE_REQUEST_MODAL)(_observed(create_request.handle_create_submit))
    # Two-step intake wizard (path -> domain -> finish).
    app.view(constants.INTAKE_PATH_MODAL)(_observed(create_request.handle_intake_path_submit))
    app.view(constants.INTAKE_ZONE_MODAL)(_observed(create_request.handle_intake_zone_submit))

    # --- answer / close / clarify -------------------------------------------
    app.action(constants.ANSWER_REQUEST_BUTTON)(_observed(answer.handle_answer_button))
    app.action(constants.MARK_ANSWERED_BUTTON)(_observed(answer.handle_mark_answered_button))
    app.action(constants.REOPEN_REQUEST_BUTTON)(_observed(answer.handle_reopen_button))
    app.action(constants.CLARIFY_REQUEST_BUTTON)(_observed(answer.handle_clarify_button))
    app.action(constants.CLOSE_REQUEST_BUTTON)(_observed(answer.handle_close_button))
    app.view(constants.ANSWER_REQUEST_MODAL)(_observed(answer.handle_answer_submit))
    app.view(constants.CLARIFY_REQUEST_MODAL)(_observed(answer.handle_clarify_submit))
    for action_id in (
        constants.RESOLVE_BUTTON, constants.PROGRESS_BUTTON, constants.REQUEST_TOOLS,
        constants.ACCEPT_HANDOVER_BUTTON, constants.RETURN_BUTTON,
    ):
        app.action(action_id)(_observed(resolution.handle_action))
    app.view(constants.RESOLUTION_MODAL)(_observed(resolution.handle_submit))
