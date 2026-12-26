"""Build the last step of request intake."""

from __future__ import annotations

from typing import Any

from django.utils.translation import gettext as _

from bolt.constants import (
    CREATE_MODAL_BACK_ACTION,
    CREATE_DETAILS_ACTION,
    CREATE_DETAILS_BLOCK,
    CREATE_OTDEL_ACTION,
    CREATE_OTDEL_BLOCK,
    CREATE_REQUEST_MODAL,
    CREATE_URGENT_ACTION,
    CREATE_URGENT_BLOCK,
    CREATE_ZONE_ACTION,
    CREATE_ZONE_BLOCK,
)
from core.services.intake import MAX_STATIC_SELECT_OPTIONS
from core.services.intake_choices import build_modal_choices, build_zone_choices
from core.services.slack_profile import format_slack_user_profile_link
from core.services.slack_text import slack_source_to_plain_input


def _zone_block(zones: list, preselected_zone_id: int | None = None) -> list[dict]:
    choices = build_zone_choices(zones)
    zone_options = choices.options
    if not zone_options:
        return [
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": _(
                            ":information_source: The team has no domains of "
                            "responsibility yet. You can skip this."
                        ),
                    }
                ],
            }
        ]
    element: dict = {
        "type": "static_select",
        "action_id": CREATE_ZONE_ACTION,
        "placeholder": {"type": "plain_text", "text": _("Choose the question's domain")},
        "options": zone_options,
    }
    # Only offer departments when the selected route supplies them.
    if preselected_zone_id is not None:
        match = next(
            (o for o in zone_options if o["value"] == str(preselected_zone_id)), None
        )
        if match:
            element["initial_option"] = match
    blocks: list[dict] = [
        {
            "type": "input",
            "block_id": CREATE_ZONE_BLOCK,
            "label": {"type": "plain_text", "text": _("Choose the question's domain")},
            "optional": False,
            "element": element,
        }
    ]
    if choices.hidden_count:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": _(
                            "_Showing the first %(limit)s domains out of %(total)s — "
                            "Slack limit. Reduce the number of the team's active "
                            "domains._"
                        )
                        % {
                            "limit": MAX_STATIC_SELECT_OPTIONS,
                            "total": choices.total,
                        },
                    }
                ],
            }
        )
    return blocks


def _otdel_block(options: list[dict]) -> list[dict]:
    """ "Department" is a required structural select with NO `initial_option`
    — a deliberate choice to not default it, unlike `_zone_block`, which
    pre-selects the domain from the wizard.

    Slack's `static_select` is hard-capped at `MAX_STATIC_SELECT_OPTIONS`
    options — over the limit, `views.open`/`views.update` are rejected
    entirely and the modal doesn't open at all. We truncate the list and add
    a context hint as a second block so admins see the problem (rather than
    silently losing the "tail" of departments), without breaking the
    required selection.
    """
    choices = build_modal_choices(options)
    blocks: list[dict] = [
        {
            "type": "input",
            "block_id": CREATE_OTDEL_BLOCK,
            "optional": False,
            "label": {"type": "plain_text", "text": _("Department")},
            "element": {
                "type": "static_select",
                "action_id": CREATE_OTDEL_ACTION,
                "placeholder": {"type": "plain_text", "text": _("Choose a department")},
                "options": choices.options,
            },
        }
    ]
    if choices.hidden_count:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": _(
                            "_Showing the first %(limit)s departments out of "
                            "%(total)s — Slack limit. Reduce the number of the "
                            "domain's active departments._"
                        )
                        % {"limit": MAX_STATIC_SELECT_OPTIONS, "total": choices.total},
                    }
                ],
            }
        )
    return blocks


def _selected_path_context(path_name: str | None) -> dict:
    path_label = path_name or "—"
    return {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": _("*Request type:* %(path)s") % {"path": path_label},
            }
        ],
    }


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


def build(
    zones: list,
    prefilled_question: str,
    private_metadata: str,
    preselected_zone_id: int | None = None,
    show_zone_block: bool = True,
    selected_path_name: str | None = None,
    preselect_urgent: bool = False,
    back_action_id: str | None = CREATE_MODAL_BACK_ACTION,
    department_options: list[dict[str, Any]] | None = None,
    resolution_workflow: bool = False,
    source_question: str = "",
    source_link: str = "",
    destination: str = "",
    original_author: str = "",
    same_channel: bool = False,
) -> dict:
    plain_question = slack_source_to_plain_input(prefilled_question)
    details_block: dict[str, Any] = {
        "type": "input",
        "block_id": CREATE_DETAILS_BLOCK,
        "optional": True,
        "label": {"type": "plain_text", "text": _("Details (optional)")},
        "element": {
            "type": "plain_text_input",
            "action_id": CREATE_DETAILS_ACTION,
            "multiline": True,
            "max_length": 1000,
            "initial_value": plain_question[:1000],
            "placeholder": {
                "type": "plain_text",
                "text": _("Add details, links, screenshots — help us understand the problem."),
            },
        },
    }

    preview: list[dict[str, Any]] = []
    if resolution_workflow:
        details_block["optional"] = bool(source_question)
        details_block["label"]["text"] = (
            _("Addition (optional)") if source_question else _("What do you need from the team?")
        )
        details_block["element"]["placeholder"]["text"] = _("Add information the team needs.")
        audience = (
            _("Discuss here. Your text will be visible to this channel's participants.")
            if same_channel
            else _(
                "Team %(team)s will see your question and all new replies and files in this thread "
                "while the request is open. Their answer will appear here."
            ) % {"team": destination}
        )
        preview.append({"type": "section", "text": {"type": "mrkdwn", "text": audience}})
        if original_author and source_question:
            author = format_slack_user_profile_link(original_author, _("the original author"))
            preview.append({
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": _(
                    "You are submitting for %(author)s. They can return the request to work."
                ) % {"author": author}}],
            })
        if source_question:
            preview.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": (
                            _("Original question: <%(link)s|full message>\n%(question)s")
                            % {
                                "link": source_link,
                                "question": source_question[:1800],
                            }
                        ),
                    },
                }
            )
        else:
            preview.append(
                {
                    "type": "context",
                    "elements": [
                        {
                            "type": "mrkdwn",
                            "text": _(
                                "Write the question you want to publish. Earlier thread messages will not be copied."
                            ),
                        }
                    ],
                }
            )

    urgent_option = {
        "text": {
            "type": "plain_text",
            "text": _("Urgent request — deadline counted in working hours"),
        },
        "value": "urgent",
    }
    urgent_element: dict = {
        "type": "checkboxes",
        "action_id": CREATE_URGENT_ACTION,
        "options": [urgent_option],
    }
    if preselect_urgent:
        urgent_element["initial_options"] = [urgent_option]
    urgent_block = {
        "type": "input",
        "block_id": CREATE_URGENT_BLOCK,
        "optional": True,
        "label": {"type": "plain_text", "text": _("Urgency")},
        "element": urgent_element,
    }

    return {
        "type": "modal",
        "callback_id": CREATE_REQUEST_MODAL,
        "private_metadata": private_metadata,
        "title": {"type": "plain_text", "text": _("New request")},
        "submit": {
            "type": "plain_text",
            "text": (
                _("Publish and notify")
                if resolution_workflow and not source_question
                else _("Create request")
                if resolution_workflow and same_channel
                else _("Send to team")
                if resolution_workflow
                else _("Send")
            ),
        },
        "close": {"type": "plain_text", "text": _("Cancel")},
        "blocks": [
            *preview,
            *(
                _zone_block(zones, preselected_zone_id)
                if show_zone_block
                else [_selected_path_context(selected_path_name)]
            ),
            *(_otdel_block(department_options) if department_options else []),
            details_block,
            urgent_block,
            *([_back_block(back_action_id)] if back_action_id else []),
        ],
    }
