"""Format mirrored text and the author's profile link."""

from __future__ import annotations

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from core.services.slack_profile import format_slack_user_profile_link
from core.services.slack_text import render_slack_source_text, truncate

_MIRROR_TEXT_LIMIT = 2900
_MIRROR_TRUNCATE_SUFFIX = _lazy(" … (truncated, full text in the source message)")


def build_mirror_prefix(
    direction: str, user_id: str, author_label: str | None = None
) -> str:
    link = format_slack_user_profile_link(user_id, author_label)
    return f"{link}: "


def build_mirror_text(
    direction: str, text: str, user_id: str, author_label: str | None = None
) -> str:
    prefix = build_mirror_prefix(direction, user_id, author_label)
    safe_text = render_slack_source_text(
        truncate(text, _MIRROR_TEXT_LIMIT, _MIRROR_TRUNCATE_SUFFIX)
    )
    return f"{prefix}{safe_text}"


def mirror_body_text(
    direction: str,
    text: str,
    user_id: str,
    files: list,
    author_label: str | None = None,
) -> str:
    body = (text or "").strip()
    if not body and files:
        body = _("_(attachment)_")
    return build_mirror_text(direction, body, user_id, author_label)
