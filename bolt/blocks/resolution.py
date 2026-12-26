"""Block Kit forms for choosing an existing solution or managing the current work period."""

from __future__ import annotations

from django.utils.translation import gettext as _

from bolt.blocks import answer_modal, clarify_modal
from bolt.constants import RESOLUTION_MODAL
from core.models import Request, ResolutionDelivery
from core.services.payload import encode_payload
from core.services.slack_text import truncate


def plain(text: str) -> dict:
    return {"type": "plain_text", "text": text}


def note(text: str) -> dict:
    return {"type": "section", "text": plain(text)}


def field(key: str, label: str, element: dict, *, optional: bool = False) -> dict:
    return {"type": "input", "block_id": key, "label": plain(label), "optional": optional, "element": element}


def choices(options: list[tuple[str, str]], action: str = "choice") -> dict:
    return {
        "type": "static_select", "action_id": action,
        "options": [{"text": plain(truncate(label, 75)), "value": key} for key, label in options],
    }


def loading() -> dict:
    return {
        "type": "modal", "title": plain(_("Request")), "close": plain(_("Close")),
        "blocks": [note(_("Loading the discussion…"))],
    }


def form(
    req: Request, actor: str, verb: str, *, replies: list[dict] | None = None,
    files: list[dict] | None = None, receipt: ResolutionDelivery | None = None,
) -> dict:
    files = (files or [])[-10:]
    view = {
        "type": "modal", "callback_id": RESOLUTION_MODAL,
        "private_metadata": encode_payload({
            "request": req.pk, "period": req.work_period, "actor": actor, "verb": verb,
            "channel": req.team_channel_id, "card": req.internal_thread_ts,
            "files": [f["id"] for f in files], "receipt": receipt.pk if receipt else None,
        }),
        "title": plain(truncate(_("Request #%(id)s") % {"id": req.pk}, 24)),
        "close": plain(_("Cancel")), "submit": plain(_("Save")),
    }
    blocks: list[dict] = []
    if receipt:
        if not receipt.message_ts:
            blocks.append(note(_("Slack did not confirm delivery. Check the original thread without resending.")))
            view["submit"] = plain(_("Check delivery"))
        elif not receipt.remaining_file_ids:
            blocks.append(note(_("Delivery was confirmed. Finish updating the card without resending.")))
            view["submit"] = plain(_("Update card"))
        elif receipt.uncertain:
            blocks.append(note(_("File delivery is unconfirmed. Contact support before sending anything else.")))
            del view["submit"]
        else:
            blocks.append(note(_("The text was sent. Only the missing attachments will be retried.")))
            blocks.append(note(", ".join(receipt.remaining_file_ids)))
            view["submit"] = plain(_("Retry attachments"))
    elif verb in ("send", "progress"):
        final = verb == "send"
        blocks.append(note(
            _("The author will see your message and selected files. Delivery marks this request as resolved.")
            if final
            else _("The author will see your question and selected files. The resolution deadline keeps running.")
        ))
        modal = answer_modal if final else clarify_modal
        fields = [b for b in modal.build(req.pk, "", files)["blocks"] if b["type"] == "input"]
        if final:
            fields[0]["label"] = plain(_("Solution for the author"))
        blocks.extend(fields)
        if not files:
            blocks.append(note(_("To attach an image, add it to the team thread and reopen this form.")))
        if not final:
            blocks.extend(progress_fields(req))
        view["submit"] = plain(_("Send solution") if final else _("Ask the author"))
    elif verb == "link":
        # A cross-channel picker must not expose the author's conversation to a team channel.
        if req.single_channel and replies:
            options = [
                (m["ts"], f"{number}. " + " ".join((m.get("text") or _("Attachment")).split()))
                for number, m in enumerate(reversed(replies[-100:]), 1)
            ]
            blocks.append(field("solution", _("Which reply solves the problem?"), choices(options, "message")))
            blocks.append(note(_("The card will link to this reply. The bot will not copy it.")))
        else:
            blocks.append(note(_("Post your solution in the original thread, then paste its Slack link here.")))
            blocks.append(field("solution", _("Link to your reply"), {"type": "url_text_input", "action_id": "link"}))
        view["submit"] = plain(_("Resolved"))
    elif verb == "handover":
        blocks.append(note(_("You remain responsible until your colleague accepts. The deadline stays the same.")))
        blocks.append(field("assignee", _("Who will take over?"), {"type": "users_select", "action_id": "user"}))
        view["submit"] = plain(_("Hand over"))
    elif verb == "cancel":
        blocks.append(note(_("This stops forwarding and closes the request without recording a solution.")))
        blocks.append(field("reason", _("Why cancel this request?"), choices([
            ("duplicate", _("Duplicate request")), ("withdrawn", _("Request withdrawn")),
        ])))
        view["submit"] = plain(_("Cancel request"))
    elif verb == "wait":
        blocks.append(note(_("The resolution deadline keeps running.")))
        blocks.extend(progress_fields(req))
    else:
        raise ValueError("Unsupported request action")
    return {**view, "blocks": blocks}


def progress_fields(req: Request) -> list[dict]:
    status = choices([
        ("working", _("In progress")), ("author", _("Waiting for the author")), ("partner", _("Waiting for a partner")),
    ])
    status["initial_option"] = next(
        o for o in status["options"] if o["value"] == (req.waiting_for or "working")
    )
    date = {"type": "datepicker", "action_id": "date"}
    if req.next_update_on:
        date["initial_date"] = req.next_update_on.isoformat()
    return [
        field("waiting", _("Current status"), status),
        field("next", _("When will you post an update?"), date, optional=True),
    ]
