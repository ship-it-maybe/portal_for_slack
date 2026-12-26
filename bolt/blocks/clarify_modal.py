"""Collect a follow-up question for the request thread."""

from __future__ import annotations

from django.utils.translation import gettext as _

from bolt.constants import (
    CLARIFY_FILES_ACTION,
    CLARIFY_FILES_BLOCK,
    CLARIFY_REQUEST_MODAL,
    CLARIFY_TEXT_ACTION,
    CLARIFY_TEXT_BLOCK,
)

_MAX_FILE_OPTIONS = 10
_OPTION_LABEL_MAX = 75


def _truncate_label(name: str) -> str:
    if len(name) <= _OPTION_LABEL_MAX:
        return name
    return name[: _OPTION_LABEL_MAX - 1] + "…"


def build(
    request_id: int,
    private_metadata: str,
    files: list[dict] | None = None,
) -> dict:
    blocks: list[dict] = [
        {
            "type": "input",
            "block_id": CLARIFY_TEXT_BLOCK,
            "label": {"type": "plain_text", "text": _("What to ask the author")},
            "element": {
                "type": "plain_text_input",
                "action_id": CLARIFY_TEXT_ACTION,
                "multiline": True,
                "max_length": 3000,
                "placeholder": {
                    "type": "plain_text",
                    "text": _("e.g. attach a screenshot, specify the environment…"),
                },
            },
        },
    ]

    files = files or []
    if files:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": _(
                            "Mark images from the thread — only the selected ones will "
                            "be sent to the author with the clarification."
                        ),
                    }
                ],
            }
        )
        shown = files[-_MAX_FILE_OPTIONS:] if len(files) > _MAX_FILE_OPTIONS else files
        options = [
            {
                "text": {
                    "type": "plain_text",
                    "text": _truncate_label(str(f.get("name") or f.get("id") or _("file"))),
                },
                "value": str(f.get("id")),
            }
            for f in shown
            if f.get("id")
        ]
        if options:
            blocks.append(
                {
                    "type": "input",
                    "block_id": CLARIFY_FILES_BLOCK,
                    "optional": True,
                    "label": {"type": "plain_text", "text": _("Attach to clarification")},
                    "element": {
                        "type": "checkboxes",
                        "action_id": CLARIFY_FILES_ACTION,
                        "options": options,
                    },
                }
            )
            if len(files) > _MAX_FILE_OPTIONS:
                blocks.append(
                    {
                        "type": "context",
                        "elements": [
                            {
                                "type": "mrkdwn",
                                "text": _(
                                    "showing the last 10 attachments; forward earlier "
                                    "ones in a separate clarification"
                                ),
                            }
                        ],
                    }
                )
    else:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": _(
                            "To attach images: upload them to this request's thread, "
                            "then click «Ask the author» again and select the files "
                            "you need."
                        ),
                    }
                ],
            }
        )

    return {
        "type": "modal",
        "callback_id": CLARIFY_REQUEST_MODAL,
        "private_metadata": private_metadata,
        "title": {"type": "plain_text", "text": _("Clarification #%(id)s") % {"id": request_id}},
        "submit": {"type": "plain_text", "text": _("Ask")},
        "close": {"type": "plain_text", "text": _("Cancel")},
        "blocks": blocks,
    }
