"""Shared intake choices for Slack and the local employee preview."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.utils.translation import gettext as _

from core.services.intake import MAX_OPTION_TEXT_LENGTH, MAX_RADIO_OPTIONS, MAX_STATIC_SELECT_OPTIONS


def plain_text(value: Any, limit: int = MAX_OPTION_TEXT_LENGTH) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def outcome_hint(owner: Any) -> str:
    return {
        "mirror": _("Creates a request for the team"),
        "suggest": _("Shows an instruction; no request"),
        "stub_link": _("Shows another channel; no request"),
        "duty_ping": _("Notifies the duty officer; no request"),
    }.get(getattr(owner, "outcome_type", ""), _("Choose a topic, then review the result"))


@dataclass(frozen=True)
class ChoiceSet:
    options: list[dict[str, Any]]
    entries: list[dict[str, Any]]
    format: str
    hidden_count: int
    total: int

    @property
    def limit_note(self) -> str:
        if not self.hidden_count:
            return ""
        return _("_Showing the first %(limit)s options out of %(total)s — Slack limit._") % {
            "limit": MAX_STATIC_SELECT_OPTIONS, "total": self.total,
        }

    def as_dict(self) -> dict[str, Any]:
        return {"entries": self.entries, "format": self.format,
                "hiddenCount": self.hidden_count, "limitNote": self.limit_note}


def build_choices(
    routes: Iterable[Any], *, allow_unsure: bool, resolution_workflow: bool = False,
) -> ChoiceSet:
    # Callers supply the active routing order; preserve it for lightweight runtime owners too.
    ordered = list(routes)
    options: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    for route in ordered:
        name, description = plain_text(route.name), plain_text(route.description)
        if resolution_workflow:
            hint = outcome_hint(route)
            if description and len(f"{name} — {hint}") <= MAX_OPTION_TEXT_LENGTH:
                name = f"{name} — {hint}"
            else:
                description = plain_text(f"{hint}. {description}" if description else hint)
        option: dict[str, Any] = {"text": {"type": "plain_text", "text": name}, "value": str(route.id)}
        if description:
            option["description"] = {"type": "plain_text", "text": description}
        options.append(option)
        entries.append({"id": str(route.id), "name": name, "description": description,
                        "isUrgent": bool(getattr(route, "is_urgent_flow", False)),
                        "outcome": getattr(route, "outcome_type", "")})
    # A fallback never displaces a configured route in a full Slack menu.
    if allow_unsure and len(options) < MAX_STATIC_SELECT_OPTIONS:
        name = _("Not sure who to ask")
        description = _("Creates a request; the team will choose the right topic")
        options.append({"text": {"type": "plain_text", "text": name}, "value": "unsure",
                        "description": {"type": "plain_text", "text": description}})
        entries.append({"id": "unsure", "name": name, "description": description,
                        "isUrgent": False, "outcome": "mirror"})
    total = len(options)
    return ChoiceSet(options=options[:MAX_STATIC_SELECT_OPTIONS], entries=entries[:MAX_STATIC_SELECT_OPTIONS],
                     format="static_select" if total > MAX_RADIO_OPTIONS else "radio_buttons",
                     hidden_count=max(0, total - MAX_STATIC_SELECT_OPTIONS), total=total)


def build_modal_choices(rows: Iterable[dict[str, Any]]) -> ChoiceSet:
    """Legacy topics and departments share the request modal's static select."""
    entries = [{"id": str(row["id"]), "name": plain_text(row["label"]), "description": ""}
               for row in rows]
    total = len(entries)
    entries = entries[:MAX_STATIC_SELECT_OPTIONS]
    options = [{"text": {"type": "plain_text", "text": row["name"]}, "value": row["id"]} for row in entries]
    return ChoiceSet(options=options, entries=entries, format="static_select",
                     hidden_count=max(0, total - MAX_STATIC_SELECT_OPTIONS), total=total)


def build_zone_choices(zones: Iterable[Any]) -> ChoiceSet:
    return build_modal_choices({"id": zone.id, "label": zone.name} for zone in zones)
