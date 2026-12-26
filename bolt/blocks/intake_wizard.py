"""Two-step intake wizard blocks for Slack modals."""

from __future__ import annotations

from typing import Any

from django.utils.translation import gettext as _

from bolt.constants import (
    INTAKE_PATH_ACTION,
    INTAKE_PATH_BLOCK,
    INTAKE_PATH_MODAL,
    INTAKE_ZONE_BACK_ACTION,
    INTAKE_ZONE_ACTION,
    INTAKE_ZONE_BLOCK,
    INTAKE_ZONE_MODAL,
)
from core.services.intake import (
    MAX_MODAL_TITLE_LENGTH,
)

from core.services.intake_choices import build_choices, plain_text as _plain_text


def _choice_element(action_id: str, choices: Any, placeholder: str) -> dict:
    element = {"type": choices.format, "action_id": action_id, "options": choices.options}
    if choices.format == "static_select":
        element["placeholder"] = {"type": "plain_text", "text": placeholder}
    return element


def _options_limit_note(choices: Any) -> dict | None:
    if not choices.hidden_count:
        return None
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": choices.limit_note}]}


def _back_block(action_id: str) -> dict:
    return {
        "type": "actions",
        "elements": [
            {
                "type": "button",
                "action_id": action_id,
                "text": {"type": "plain_text", "text": _("Back")},
                "value": "back",
            }
        ],
    }


def build_path_step(paths: list, private_metadata: str, resolution_workflow: bool = False) -> dict:
    choices = build_choices(paths, allow_unsure=resolution_workflow, resolution_workflow=resolution_workflow)
    limit_note = _options_limit_note(choices)
    blocks = [
        {
            "type": "input",
            "block_id": INTAKE_PATH_BLOCK,
            "label": {"type": "plain_text", "text": _("What is your question about?")},
            "element": _choice_element(
                INTAKE_PATH_ACTION,
                choices,
                _("Choose an option"),
            ),
        }
    ]
    if limit_note is not None:
        blocks.append(limit_note)
    return {
        "type": "modal",
        "callback_id": INTAKE_PATH_MODAL,
        "private_metadata": private_metadata,
        "title": {"type": "plain_text", "text": _("New request")},
        "submit": {"type": "plain_text", "text": _("Next")},
        "close": {"type": "plain_text", "text": _("Cancel")},
        "blocks": blocks,
    }


def build_zone_step(path: Any, zones: list, private_metadata: str, resolution_workflow: bool = False) -> dict:
    choices = build_choices(zones, allow_unsure=False, resolution_workflow=resolution_workflow)
    limit_note = _options_limit_note(choices)
    blocks = [
        {
            "type": "input",
            "block_id": INTAKE_ZONE_BLOCK,
            "label": {"type": "plain_text", "text": _("What is the question about?")},
            "element": _choice_element(
                INTAKE_ZONE_ACTION,
                choices,
                _("Choose an option"),
            ),
        }
    ]
    if limit_note is not None:
        blocks.append(limit_note)
    blocks.append(_back_block(INTAKE_ZONE_BACK_ACTION))
    return {
        "type": "modal",
        "callback_id": INTAKE_ZONE_MODAL,
        "private_metadata": private_metadata,
        "title": {
            "type": "plain_text",
            "text": _plain_text(path.name or _("What is the question about?"), MAX_MODAL_TITLE_LENGTH),
        },
        "submit": {"type": "plain_text", "text": _("Next")},
        "close": {"type": "plain_text", "text": _("Cancel")},
        "blocks": blocks,
    }
