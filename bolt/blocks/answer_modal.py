"""Build the reply form, including the optional image picker."""

from __future__ import annotations

from django.utils.translation import gettext as _

from bolt.constants import (
    ANSWER_ANON_ACTION,
    ANSWER_ANON_BLOCK,
    ANSWER_FILES_ACTION,
    ANSWER_FILES_BLOCK,
    ANSWER_REQUEST_MODAL,
    ANSWER_TEXT_ACTION,
    ANSWER_TEXT_BLOCK,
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
            "block_id": ANSWER_TEXT_BLOCK,
            "label": {"type": "plain_text", "text": _("Answer text")},
            # Formatting, links, and emoji are needed here: rich_text_input
            # gives Slack's native editor (formatting toolbar, link insertion,
            # emoji picker); its structured value is converted to mrkdwn in
            # `core/services/rich_text.py`, so nothing further down the answer
            # path changes.
            "element": {
                "type": "rich_text_input",
                "action_id": ANSWER_TEXT_ACTION,
            },
        },
        {
            "type": "input",
            "block_id": ANSWER_ANON_BLOCK,
            "optional": True,
            "label": {"type": "plain_text", "text": _("Anonymity")},
            "element": {
                "type": "checkboxes",
                "action_id": ANSWER_ANON_ACTION,
                "options": [
                    {
                        "text": {
                            "type": "plain_text",
                            "text": _("Send anonymously (on behalf of the team)"),
                        },
                        "value": "anon",
                    }
                ],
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
                            "be sent to the author with the answer."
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
                    "block_id": ANSWER_FILES_BLOCK,
                    "optional": True,
                    "label": {"type": "plain_text", "text": _("Attach to answer")},
                    "element": {
                        "type": "checkboxes",
                        "action_id": ANSWER_FILES_ACTION,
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
                                    "ones in a separate answer"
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
                            "There is no separate «Attach» button. To attach images: "
                            "upload them to this request's thread, then click "
                            "«Send answer» again and select the files you need."
                        ),
                    }
                ],
            }
        )

    return {
        "type": "modal",
        "callback_id": ANSWER_REQUEST_MODAL,
        "private_metadata": private_metadata,
        "title": {"type": "plain_text", "text": _("Answer to request #%(id)s") % {"id": request_id}},
        "submit": {"type": "plain_text", "text": _("Send")},
        "close": {"type": "plain_text", "text": _("Cancel")},
        "blocks": blocks,
    }
