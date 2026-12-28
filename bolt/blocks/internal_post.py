"""Format the request card for the team channel."""

from __future__ import annotations

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from bolt.constants import (
    ACCEPT_HANDOVER_BUTTON,
    ANSWER_REQUEST_BUTTON,
    CLARIFY_REQUEST_BUTTON,
    CLOSE_REQUEST_BUTTON,
    MARK_ANSWERED_BUTTON,
    PROGRESS_BUTTON,
    REQUEST_TOOLS,
    RESOLVE_BUTTON,
    RETURN_BUTTON,
)
from core.models import Request, RequestStatus, RequestUrgency
from core.services.internal_card_status import status_badge
from core.services.mirror_pipeline import is_self_mirror
from core.services.sla_format import format_resolution_deadline, format_sla_deadline
from core.services.slack_profile import format_slack_user_profile_link
from core.services.slack_permalink import slack_archive_permalink, source_thread_permalink
from core.services.slack_text import escape_slack_text, render_slack_source_text, truncate

_BODY_LIMIT = 2900
_TRUNCATE_SUFFIX = _lazy(" … (text truncated, full text in the source thread)")


def _label(text: str) -> dict:
    return {"type": "plain_text", "text": text}


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def _actions(req: Request, *, source: bool) -> list[dict]:
    key = f"{req.pk}:{req.work_period}"

    def button(action: str, label: str, verb: str) -> dict:
        return {"type": "button", "action_id": action, "text": _label(label), "value": f"{verb}:{key}"}

    elements: list[dict] = []
    if req.resolved_at and source and req.author_user_id:
        elements.append(button(RETURN_BUTTON, _("Return to work"), "return"))
    if req.status == RequestStatus.OPEN and (req.single_channel or not source):
        if req.owner_id:
            if req.single_channel:
                primary = button(RESOLVE_BUTTON, _("Resolved"), "link")
            else:
                primary = button(RESOLVE_BUTTON, _("Send solution"), "send")
            elements.append({**primary, "style": "primary"})
            if not req.single_channel:
                elements.append(button(PROGRESS_BUTTON, _("Ask the author"), "progress"))
        if req.replacement_user_id or not req.owner_id:
            label = _("Accept handover") if req.owner_id else _("Take ownership")
            elements.append(button(ACCEPT_HANDOVER_BUTTON, label, "accept"))
        if req.owner_id:
            choices = [("wait", _("Update progress")), ("handover", _("Hand over"))]
            if not req.single_channel:
                choices.insert(0, ("link", _("Link a reply already sent")))
            choices.append(("cancel", _("Cancel request")))
            elements.append({
                "type": "overflow", "action_id": REQUEST_TOOLS,
                "options": [{"text": _label(label), "value": f"{verb}:{key}"} for verb, label in choices],
            })
    return [{"type": "actions", "elements": elements}] if elements else []


def _status_text(req: Request, *, source: bool, notify_duty: bool = False) -> str:
    if req.cancellation_reason:
        return _("*#%(id)s · Cancelled* — %(reason)s") % {
            "id": req.id, "reason": req.get_cancellation_reason_display(),
        }
    if req.resolved_at:
        line = _("*#%(id)s · Resolved*") % {"id": req.id}
        if req.resolution_ts and (source or req.share_source_context):
            link = slack_archive_permalink(req.source_channel_id, req.resolution_ts, thread_ts=req.source_root_ts)
            line += " · " + _("<%(link)s|View solution>") % {"link": link}
        if not source and not req.single_channel:
            line += " · " + _("Delivered to the original thread")
        return line
    lines = [_("*#%(id)s · In progress*") % {"id": req.id}]
    if req.urgency == RequestUrgency.URGENT:
        lines[0] += " · " + _(":rotating_light: *URGENT*")
    if req.owner_id:
        name = req.duty_user_name if req.owner_id == req.duty_user_id else ""
        owner = f"<@{req.owner_id}>" if notify_duty else format_slack_user_profile_link(req.owner_id, name)
        lines.append(_("Assignee: %(owner)s") % {"owner": owner})
        if notify_duty and req.additional_duty_user_ids:
            people = " ".join(f"<@{uid}>" for uid in req.additional_duty_user_ids)
            lines.append(_("Also on duty: %(people)s") % {"people": people})
    else:
        lines.append(_("An assignee is needed."))
        if notify_duty and (coordinator := req.team.admins.order_by("pk").first()):
            lines.append(_("<@%(user)s>, please assign this request.") % {"user": coordinator.slack_user_id})
    if req.replacement_user_id and (not source or req.single_channel):
        lines.append(_("Handover pending: %(user)s") % {
            "user": format_slack_user_profile_link(req.replacement_user_id),
        })
    if req.sla_deadline:
        deadline = format_resolution_deadline(req.sla_deadline, req.team)
        lines.append(_("Resolve by %(deadline)s") % {"deadline": deadline})
    if req.waiting_for:
        lines.append(_("Waiting for the author") if req.waiting_for == "author" else _("Waiting for a partner"))
    if req.next_update_on:
        lines.append(_("Next update: %(day)s") % {"day": req.next_update_on.isoformat()})
    return "\n".join(lines)


def build_source_status(req: Request) -> list[dict]:
    """A separate source never exposes the team channel, its comments or handover controls."""
    text = _status_text(req, source=True)
    if req.status == RequestStatus.OPEN:
        text += "\n" + _("The team sees new messages and files in this thread until the request is resolved.")
    return [_section(text), *_actions(req, source=True)]


def _resolution_card(req: Request, notify_duty: bool) -> list[dict]:
    text = _status_text(req, source=req.single_channel, notify_duty=notify_duty)
    topic = req.zone or req.intake_path
    if topic:
        text += "\n" + escape_slack_text(topic.name)
    if not req.single_channel:
        author = format_slack_user_profile_link(req.author_user_id, req.author_name)
        text += "\n" + _("From %(author)s") % {"author": author}
        if req.share_source_context:
            link = slack_archive_permalink(req.source_channel_id, req.source_root_ts)
            text += " · " + _("<%(link)s|Original question>") % {"link": link}
    blocks = [_section(text)]
    if not req.single_channel and req.share_source_context and req.question_text:
        body = render_slack_source_text(req.question_text.strip())
        blocks.append(_section("> " + truncate(body, _BODY_LIMIT, suffix=_TRUNCATE_SUFFIX)))
    if req.question_addition:
        if req.requested_by_user_id and req.requested_by_user_id != req.author_user_id:
            label = _("Added by %(user)s") % {"user": format_slack_user_profile_link(req.requested_by_user_id)}
            blocks.append(_section(label))
        # Escaping expands &, < and >. Never lose text entered only in the form.
        for start in range(0, len(req.question_addition), _BODY_LIMIT):
            blocks.append(_section(req.question_addition[start:start + _BODY_LIMIT]))
    return [*blocks, *_actions(req, source=req.single_channel)]


def build(req: Request, *, notify_duty: bool = False) -> list[dict]:
    if req.resolution_workflow:
        return _resolution_card(req, notify_duty)
    urgency_badge = (
        _(":rotating_light: *URGENT*\n")
        if req.urgency == RequestUrgency.URGENT
        else ""
    )
    badge = status_badge(req)
    domain_str = escape_slack_text(
        req.zone.name
        if req.zone
        else (req.intake_path.name if req.intake_path else "—")
    )
    duty_str = (
        format_slack_user_profile_link(req.duty_user_id, req.duty_user_name)
        if req.duty_user_id
        else _("not assigned")
    )
    source = source_thread_permalink(req)
    deadline_str = format_sla_deadline(req.sla_deadline, team=req.team)
    author_link = format_slack_user_profile_link(req.author_user_id, req.author_name)

    header = _(
        "%(urgency_badge)s%(badge)s*Request #%(id)s* from %(author_link)s\n"
        "*Domain:* %(domain)s\n"
        "*Duty:* %(duty)s\n"
        "*SLA by:* %(deadline)s\n"
        "*Source thread:* <%(source)s|link>"
    ) % {
        "urgency_badge": urgency_badge,
        "badge": badge,
        "id": req.id,
        "author_link": author_link,
        "domain": domain_str,
        "duty": duty_str,
        "deadline": deadline_str,
        "source": source,
    }

    # New questions and root edits use Slack wire text; escaping again breaks
    # quotes. Legacy rows may still contain plain Details text (no migration).
    body_text = render_slack_source_text(req.question_text.strip()) or _(
        "_(no description — see the source thread)_"
    )
    body_text = truncate(body_text, _BODY_LIMIT, suffix=_TRUNCATE_SUFFIX)

    blocks: list[dict] = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": header},
        },
        {"type": "divider"},
    ]
    shared = is_self_mirror(req)
    if not shared:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"> {body_text}"},
        })
    if req.status in (RequestStatus.OPEN, RequestStatus.ANSWERED):
        if req.status == RequestStatus.ANSWERED:
            close_label = _("Close request")
            close_confirm = _(
                "We will close the request. You won't be able to reply after closing."
            )
        else:
            close_label = _("Close without an answer")
            close_confirm = _("We will close the request and stop mirroring.")
        if shared:
            answer_button = {
                "type": "button",
                "style": "primary",
                "text": {"type": "plain_text", "text": _("Answered")},
                "action_id": MARK_ANSWERED_BUTTON,
                "value": str(req.id),
            }
        else:
            answer_button = {
                "type": "button",
                "style": "primary",
                "text": {"type": "plain_text", "text": _("Send answer")},
                "action_id": ANSWER_REQUEST_BUTTON,
                "value": str(req.id),
            }
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    answer_button,
                    *([] if shared else [{
                        "type": "button",
                        "text": {"type": "plain_text", "text": _("Ask the author")},
                        "action_id": CLARIFY_REQUEST_BUTTON,
                        "value": str(req.id),
                    }]),
                    {
                        "type": "button",
                        "style": "danger",
                        "text": {"type": "plain_text", "text": close_label},
                        "action_id": CLOSE_REQUEST_BUTTON,
                        "value": str(req.id),
                        "confirm": {
                            "title": {"type": "plain_text", "text": _("Close the request?")},
                            "text": {"type": "mrkdwn", "text": close_confirm},
                            "confirm": {"type": "plain_text", "text": _("Close")},
                            "deny": {"type": "plain_text", "text": _("Cancel")},
                        },
                    },
                ],
            }
        )
    elif req.status == RequestStatus.CLOSED:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": _(
                            "_Buttons are hidden — new messages in this thread "
                            "are not mirrored._"
                        ),
                    }
                ],
            }
        )
    return blocks
