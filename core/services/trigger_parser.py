"""Recognize commands, mentions and replies eligible for forwarding."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

_TRIGGER_WORD = r"([a-zA-Z0-9_\-]{1,32})"
_TAIL = r"(?:[\s\u00a0]+([\s\S]*))?\s*$"

_LEADING_INVISIBLE = (
    "\u200b\u200c\u200d\u200e\u200f"  # ZWSP/ZWNJ/ZWJ/LRM/RLM
    "\u202a\u202b\u202c\u202d\u202e"  # LRE/RLE/PDF/LRO/RLO
    "\u2060\u2061\u2062\u2063\u2064"  # WJ + invisible math operators
    "\u2066\u2067\u2068\u2069"  # LRI/RLI/FSI/PDI
    "\ufeff"  # BOM / ZWNBSP
)


def strip_leading_invisible(text: str) -> str:
    idx = 0
    for ch in text:
        if ch.isspace() or ch in _LEADING_INVISIBLE or unicodedata.category(ch) == "Cf":
            idx += 1
            continue
        break
    return text[idx:]


@dataclass(frozen=True)
class ParsedTrigger:
    trigger: str
    tail: str
    prefix: str = ""
    at_start: bool = True


# The prefix set (global + per-team overrides) changes rarely — cache the
# compiled regex keyed by the tuple of sorted prefixes so we don't call
# re.compile on every message in a watched channel (already done for
# _MENTION_REGEX below, except that set is static).
#
# No `^` here — the trigger is searched for ANYWHERE in the text, not just at
# the start. The trigger word is unique enough that false positives inside
# arbitrary text are an accepted, rare tradeoff.
@lru_cache(maxsize=32)
def _compile_any_prefix_regex(ordered: tuple[str, ...]) -> re.Pattern[str]:
    alt = "|".join(re.escape(p) for p in ordered)
    return re.compile(rf"({alt}){_TRIGGER_WORD}{_TAIL}")


def parse_trigger_any(
    text: str | None, prefixes: list[str]
) -> ParsedTrigger | None:
    if not text or not prefixes:
        return None
    ordered = tuple(sorted({p for p in prefixes if p}, key=len, reverse=True))
    if not ordered:
        return None
    text = strip_leading_invisible(text)
    regex = _compile_any_prefix_regex(ordered)
    for match in regex.finditer(text):
        trigger = match.group(2)
        # Skip approximations such as ~47 and keep looking for a real command.
        if not any(ch.isalpha() for ch in trigger):
            continue
        return ParsedTrigger(
            trigger=trigger.lower(),
            tail=(match.group(3) or "").strip(),
            prefix=match.group(1),
            at_start=match.start() == 0,
        )
    return None


_MENTION_REGEX = re.compile(rf"^\s*<@[UW][A-Z0-9]+>\s+{_TRIGGER_WORD}{_TAIL}")


def parse_mention(text: str | None) -> ParsedTrigger | None:
    if not text:
        return None
    text = strip_leading_invisible(text)
    match = _MENTION_REGEX.match(text)
    if not match:
        return None
    return ParsedTrigger(trigger=match.group(1).lower(), tail=(match.group(2) or "").strip())


def _message_event_common_ok(event: dict, bot_user_id: str | None = None) -> bool:
    if event.get("bot_id"):
        return False
    if event.get("hidden"):
        return False
    if event.get("channel_type") in ("im", "mpim"):
        return False
    if bot_user_id and event.get("user") == bot_user_id:
        return False
    return True


def is_processable_message(event: dict, bot_user_id: str | None = None) -> bool:
    if not _message_event_common_ok(event, bot_user_id):
        return False
    if not event.get("text"):
        return False
    subtype = event.get("subtype")
    if subtype not in (None, "thread_broadcast", "file_share"):
        return False
    return True


def is_mirrorable_message(event: dict, bot_user_id: str | None = None) -> bool:
    """Accept replies with text, files or both."""
    if not _message_event_common_ok(event, bot_user_id):
        return False
    subtype = event.get("subtype")
    if subtype not in (None, "thread_broadcast", "file_share"):
        return False
    text = (event.get("text") or "").strip()
    files = event.get("files") or []
    return bool(text or files)
