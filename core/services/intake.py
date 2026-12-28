"""Resolve an intake route and render its message without making Slack calls."""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.utils.translation import gettext, gettext_lazy as _

from core.models import IntakePath, IntakeTemplate, Zone, ZoneOutcomeType

# Placeholders allowed in outcome templates. The list is fixed on purpose —
# extend deliberately, not just because something happens to be usable.
#
# `{links}` was removed: it never had a real data source (the caller always
# passed `render_template(..., links="")`), so the placeholder always
# rendered to an empty string — a trap for an admin who assumes it's
# substituting something. Links to boards/collections live as literal text
# in the template body instead.
ALLOWED_TEMPLATE_PLACEHOLDERS = frozenset({"duty_mention", "channel_link", "user"})

_PLACEHOLDER_RE = re.compile(r"\{(\w*)\}")
_CHANNEL_ID_RE = re.compile(r"^[CGD][A-Z0-9]+$")

# Block Kit hard-limits `radio_buttons`/`checkboxes` to 10 options. Shared
# threshold for `bolt/blocks/intake_wizard.py` (radio_buttons vs static_select
# choice on wizard steps) and `core/dashboards.py` (tree preview — "falls
# back to select" marker), so the number doesn't drift between the two
# places. Lives here (not in bolt/) because core/dashboards.py can't import
# bolt/ (core doesn't depend on bolt).
MAX_RADIO_OPTIONS = 10

# Block Kit hard-limits `static_select` to 100 options (unlike the soft
# `MAX_RADIO_OPTIONS` threshold above, this isn't "switch widgets" — it's a
# Slack API hard limit, exceeding it rejects `views.open`/`views.update`
# entirely). Lives here for the same reason as `MAX_RADIO_OPTIONS` — a
# shared threshold for core and bolt.
MAX_STATIC_SELECT_OPTIONS = 100

MAX_OPTION_TEXT_LENGTH = 75
MAX_MODAL_TITLE_LENGTH = 24
MAX_TEMPLATE_TEXT_LENGTH = 3000


def validate_template_placeholders(text: str) -> None:
    for match in _PLACEHOLDER_RE.finditer(text or ""):
        name = match.group(1)
        if name not in ALLOWED_TEMPLATE_PLACEHOLDERS:
            raise ValidationError(
                _("Unknown variable «{%(name)s}». Use one of: %(allowed)s.")
                % {
                    "name": name,
                    "allowed": ", ".join(sorted(ALLOWED_TEMPLATE_PLACEHOLDERS)),
                }
            )


def format_duty_mention(duty_user_id: str | None) -> str:
    return f"<@{duty_user_id}>" if duty_user_id else ""


def format_channel_link(channel_id: str | None) -> str:
    raw = (channel_id or "").strip()
    if not raw:
        return ""
    if raw.startswith("<#") and raw.endswith(">"):
        return raw
    if _CHANNEL_ID_RE.fullmatch(raw):
        return f"<#{raw}>"
    return f"#{raw.lstrip('#')}"


def render_template(
    text: str,
    *,
    duty_mention: str = "",
    channel_link: str = "",
    user: str = "",
) -> str:
    rendered = text
    for name, value in (
        ("duty_mention", duty_mention),
        ("channel_link", channel_link),
        ("user", user),
    ):
        rendered = rendered.replace("{" + name + "}", value)
    return rendered


OutcomeOwner = Zone | IntakePath


@dataclass(frozen=True)
class ZoneOutcome:

    outcome_type: str
    target_channel_id: str
    duty_role: str
    template_text: str


def has_direct_outcome(path: IntakePath) -> bool:
    """Paths without an action lead to a choice of topics."""
    return bool(path.outcome_type)


def resolve_outcome(zone: OutcomeOwner) -> ZoneOutcome:
    """Choose the effective outcome for a zone."""
    parent = getattr(zone, "parent", None)

    def pick(attr: str) -> str:
        own = getattr(zone, attr, "") or ""
        if own or parent is None:
            return own
        return getattr(parent, attr, "") or ""

    if zone.template_id:
        template_text = zone.template.text  # type: ignore[union-attr]
    elif parent is not None and parent.template_id:
        template_text = parent.template.text
    else:
        template_text = ""

    return ZoneOutcome(
        outcome_type=pick("outcome_type"),
        target_channel_id=pick("target_channel_id"),
        duty_role=pick("duty_role"),
        template_text=template_text,
    )


def request_duty_role(
    path: IntakePath | None, zone: Zone | None, department: Zone | None = None,
) -> str:
    """Use the most specific selected role, including legacy routes without a path."""
    return next((item.duty_role for item in (department, zone, path) if item and item.duty_role), "default")


@dataclass(frozen=True)
class InstantReply:
    text: str
    notification: str = ""


def instant_reply(
    outcome: ZoneOutcome, *, duty_mention: str, user: str, resolution_workflow: bool,
) -> InstantReply:
    """Preview and delivery share the author's response and any public duty notification."""
    ping = outcome.outcome_type == ZoneOutcomeType.DUTY_PING
    link = outcome.outcome_type == ZoneOutcomeType.STUB_LINK
    channel = format_channel_link(outcome.target_channel_id)
    if link and not valid_channel_target(outcome.target_channel_id or ""):
        return InstantReply(gettext("This channel link is unavailable. Contact the team or choose another topic."))
    if ping and not duty_mention:
        return InstantReply(gettext(
            "We could not find a duty officer. Contact the team directly or choose another topic."
        ))

    template = outcome.template_text or (
        gettext("{duty_mention}, please take a look at this question.")
        if ping else gettext("Take a look here: {channel_link}")
    )
    if ping:
        # A static person or broadcast in a legacy template can page the wrong shift.
        template = re.sub(r"<(?:@[^>]+|!(?:channel|everyone|here|subteam)[^>]*)>", "", template)
    text = render_template(
        template, duty_mention=duty_mention or gettext("no one is on duty today"),
        channel_link=channel, user=user,
    )
    if ping:
        first, found, rest = text.partition(duty_mention)
        if found:
            notification = first + duty_mention + rest.replace(duty_mention, "")
        else:
            notification = f"{duty_mention} {text}"
        if duty_mention.count("<@") > 1:
            return InstantReply(gettext("The duty officers were notified in this thread."), notification.strip())
        return InstantReply(gettext("The duty officer was notified in this thread."), notification.strip())
    if link and channel not in text:
        text = f"{text} {channel}"
    if not resolution_workflow:
        return InstantReply(text)
    if link:
        note = gettext("No request was created. Your text was not forwarded. Continue in the recommended channel.")
    else:
        note = gettext("No request was created. This is an instruction; your text was not forwarded.")
    return InstantReply(f"{text}\n{note}")


def needs_request(outcome_type: str) -> bool:
    return outcome_type == ZoneOutcomeType.MIRROR


def _link_template_error() -> str:
    return gettext("Include {channel_link} in the reply, or leave the template empty to use the default link.")


def validate_link_template(template: IntakeTemplate) -> None:
    """Editing shared text must not hide the destination of an active action."""
    if not template.pk or "{channel_link}" in template.text:
        return
    for owners in (template.intake_paths, template.zones):
        linked = owners.filter(is_active=True, outcome_type=ZoneOutcomeType.STUB_LINK).first()
        if linked:
            raise ValidationError({"text": gettext("Used by %(name)s. %(error)s") % {
                "name": linked.name, "error": _link_template_error(),
            }})


def valid_channel_target(target: str, *, allow_legacy: bool = True) -> bool:
    """CSV and backup files can still refer to channels by name or Slack markup."""
    if re.fullmatch(r"[CG][A-Z0-9]{1,31}", target):
        return True
    return allow_legacy and len(target) <= 32 and bool(
        re.fullmatch(r"#?[a-z0-9][a-z0-9_-]*|<#[CG][A-Z0-9]+(?:\|[a-z0-9_-]+)?>", target)
    )


def outcome_problems(zone: OutcomeOwner) -> list[str]:
    problems: list[str] = []
    if getattr(zone, "parent_id", None) is not None:
        if not zone.duty_role:
            problems.append(
                str(_("The department must have its own duty role set."))
            )
        return problems
    template_text = zone.template.text if zone.template_id else ""  # type: ignore[union-attr]
    if not zone.outcome_type:
        if (
            zone.target_channel_id
            or zone.duty_role
            or zone.template_id
            or zone.duty_calendar_id is not None
        ):
            problems.append(
                str(
                    _(

                            "Select a bot action for this request type, or clear the channel, duty role and "
                            "reply template fields."
                    )
                )
            )
        return problems
    if zone.outcome_type == ZoneOutcomeType.STUB_LINK:
        if not zone.is_active:
            return []
        if not valid_channel_target(zone.target_channel_id or ""):
            problems.append(str(_(
                "Enter a Slack channel ID such as C0123ABCDEF. Put web links in the reply text."
            )))
        if zone.template_id and "{channel_link}" not in template_text:
            problems.append(_link_template_error())
    elif zone.outcome_type == ZoneOutcomeType.DUTY_PING:
        if not zone.duty_role:
            problems.append(
                str(_("Select a duty role for «Notify the duty officer»."))
            )
    elif zone.outcome_type == ZoneOutcomeType.SUGGEST:
        if not zone.template_id:
            problems.append(
                str(_("Select a reply template for «Show a saved reply»."))
            )
    return problems
