"""Escape user input for Slack messages and exported tables."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from django.utils.functional import _StrOrPromise

_ENTITY_RE = re.compile(r"<([^<>]*)>")
_SAFE_ENTITY_RE = re.compile(r"^(#|https?:|mailto:|tel:)", re.IGNORECASE)

_USER_MENTION_RE = re.compile(r"^@(?P<id>[UWB][A-Z0-9]+)(?:\|(?P<label>.*))?$")
_BROADCAST_RE = re.compile(r"^!(?P<name>channel|here|everyone)$", re.IGNORECASE)
_SUBTEAM_RE = re.compile(r"^!subteam\^[A-Z0-9]+(?:\|(?P<handle>.*))?$", re.IGNORECASE)


def _escape_plain(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_preescaped(text: str) -> str:
    return text.replace("<", "&lt;").replace(">", "&gt;")


def slack_source_to_plain_input(text: str) -> str:
    """Decode Slack's three entities once outside explicit safe Slack links.

    A plain input also accepts `<url|label>` markup. Those tokens must stay
    opaque: decoding `&gt;` in a label would turn it into the closing delimiter.
    `escape_slack_text` preserves the same safe tokens when the input returns.
    """
    def decode_plain(part: str) -> str:
        return part.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")

    out: list[str] = []
    last = 0
    for match in _ENTITY_RE.finditer(text):
        out.append(decode_plain(text[last : match.start()]))
        raw = match.group(0)
        out.append(raw if _SAFE_ENTITY_RE.match(match.group(1)) else decode_plain(raw))
        last = match.end()
    out.append(decode_plain(text[last:]))
    return "".join(out)


def render_slack_source_text(text: str | None) -> str:
    """Preserve the escaping Slack has already applied to event text."""
    if not text:
        return ""
    out: list[str] = []
    last = 0
    for m in _ENTITY_RE.finditer(text):
        out.append(_escape_preescaped(text[last : m.start()]))
        out.append(_render_source_entity(m.group(1), m.group(0)))
        last = m.end()
    out.append(_escape_preescaped(text[last:]))
    return "".join(out)


def _render_source_entity(inner: str, raw: str) -> str:
    if _SAFE_ENTITY_RE.match(inner):
        return raw

    mention = _USER_MENTION_RE.match(inner)
    if mention:
        from core.services.slack_profile import format_slack_user_profile_link

        return format_slack_user_profile_link(
            mention.group("id"), mention.group("label") or ""
        )

    broadcast = _BROADCAST_RE.match(inner)
    if broadcast:
        return f"@{broadcast.group('name').lower()}"

    subteam = _SUBTEAM_RE.match(inner)
    if subteam:
        handle = (subteam.group("handle") or "").strip()
        if not handle:
            return "@group"
        return handle if handle.startswith("@") else f"@{handle}"

    return _escape_preescaped(raw)


def escape_slack_text(text: str | None) -> str:
    if not text:
        return ""
    out: list[str] = []
    last = 0
    for m in _ENTITY_RE.finditer(text):
        out.append(_escape_plain(text[last : m.start()]))
        inner = m.group(1)
        if _SAFE_ENTITY_RE.match(inner):
            out.append(m.group(0))
        else:
            out.append(_escape_plain(m.group(0)))
        last = m.end()
    out.append(_escape_plain(text[last:]))
    return "".join(out)


def truncate(text: str, limit: int, suffix: str | _StrOrPromise = "…") -> str:
    if len(text) <= limit:
        return text
    cut = max(0, limit - len(suffix))
    return text[:cut] + str(suffix)


def csv_safe(value: object) -> str:
    """Protect CSV fields that spreadsheet applications may interpret as formulas."""
    s = "" if value is None else str(value)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s
