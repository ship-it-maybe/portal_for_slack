"""Read Slack profile details for display names and reporting."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from django.core.cache import cache
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from core.services.settings_resolver import get_department_field_id

logger = logging.getLogger("support_comms.slack_profile")

_DEPARTMENT_LABEL_HINTS = ("depart", "отдел", "департамент", "division")

_PROFILE_CACHE_TTL = 300


def _safe_cache_get(key: str) -> Any:
    try:
        return cache.get(key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("profile cache get failed (%s): %s — fallback to Slack API", key, exc)
        return None


def _safe_cache_set(key: str, value: Any) -> None:
    try:
        cache.set(key, value, _PROFILE_CACHE_TTL)
    except Exception as exc:  # noqa: BLE001
        logger.warning("profile cache set failed (%s): %s", key, exc)


@dataclass(frozen=True)
class SlackAuthorProfile:
    name: str
    department: str


def fetch_author_profile(client: WebClient, user_id: str) -> SlackAuthorProfile:
    cache_key = f"slackprofile:author:{user_id}"
    cached = _safe_cache_get(cache_key)
    if cached is not None:
        cached_name, cached_department = cached
        return SlackAuthorProfile(name=cached_name, department=cached_department)

    name = ""
    department = ""

    try:
        info = client.users_info(user=user_id)
        user = info.get("user") or {}
        profile = user.get("profile") or {}
        name = (
            profile.get("real_name_normalized")
            or profile.get("real_name")
            or profile.get("display_name_normalized")
            or profile.get("display_name")
            or user.get("real_name")
            or user.get("name")
            or ""
        )
        department = _extract_department_from_profile(profile)
        if not department:
            department = profile.get("title") or ""
    except SlackApiError as exc:
        from core.services.log_redact import pseudonymize

        logger.warning(
            "users.info failed for %s: %s", pseudonymize(user_id), exc.response.get("error")
        )
    except Exception as exc:
        from core.services.log_redact import pseudonymize

        logger.warning("users.info unexpected error for %s: %s", pseudonymize(user_id), exc)

    if not department:
        department = _try_users_profile_get(client, user_id)

    result = SlackAuthorProfile(name=name.strip()[:128], department=department.strip()[:128])
    # A department without a name must not block another name lookup.
    if result.name:
        _safe_cache_set(cache_key, (result.name, result.department))
    return result


def fetch_user_display_name(client: WebClient, user_id: str) -> str:
    cache_key = f"slackprofile:name:{user_id}"
    cached = _safe_cache_get(cache_key)
    if cached is not None:
        return cached

    try:
        info = client.users_info(user=user_id)
        user = info.get("user") or {}
        profile = user.get("profile") or {}
        name = (
            profile.get("real_name_normalized")
            or profile.get("real_name")
            or profile.get("display_name_normalized")
            or profile.get("display_name")
            or user.get("real_name")
            or user.get("name")
            or ""
        )
    except SlackApiError as exc:
        from core.services.log_redact import pseudonymize

        logger.warning(
            "users.info failed for %s: %s", pseudonymize(user_id), exc.response.get("error")
        )
        return ""
    except Exception as exc:
        from core.services.log_redact import pseudonymize

        logger.warning("users.info unexpected error for %s: %s", pseudonymize(user_id), exc)
        return ""

    name = name.strip()[:128]
    if name:
        _safe_cache_set(cache_key, name)
    return name


def format_laconic_user_message(
    user_id: str,
    display_name: str | None,
    text: str,
    *,
    suffix: str = "",
    escape: bool = True,
) -> str:
    from core.services.slack_text import escape_slack_text

    link = format_slack_user_profile_link(user_id, display_name)
    body = escape_slack_text(text) if escape else text
    msg = f"{link}: {body}"
    return f"{msg}{suffix}" if suffix else msg


def format_slack_user_profile_link(user_id: str, display_name: str | None = None) -> str:
    """Link to a profile without notifying the user."""
    if not user_id:
        return "—"
    from core.slack_deeplinks import user_link

    label = (display_name or "").strip()
    for ch in "|<>":
        label = label.replace(ch, " ")
    label = " ".join(label.split())
    if not label:
        label = user_id
    return f"<{user_link(user_id)}|{label}>"


def _extract_department_from_profile(profile: dict) -> str:
    fields = profile.get("fields") or {}
    if not isinstance(fields, dict):
        return ""

    explicit_id = (get_department_field_id() or "").strip()
    if explicit_id:
        fv = fields.get(explicit_id) or {}
        value = (fv.get("value") or "").strip()
        if value:
            return value

    for _fid, fv in fields.items():
        if not isinstance(fv, dict):
            continue
        label = (fv.get("label") or "").lower()
        if any(hint in label for hint in _DEPARTMENT_LABEL_HINTS):
            value = (fv.get("value") or "").strip()
            if value:
                return value
    return ""


def _try_users_profile_get(client: WebClient, user_id: str) -> str:
    try:
        resp = client.users_profile_get(user=user_id)
    except SlackApiError as exc:
        from core.services.log_redact import pseudonymize

        logger.debug(
            "users.profile.get unavailable for %s: %s",
            pseudonymize(user_id), exc.response.get("error"),
        )
        return ""
    except Exception as exc:
        from core.services.log_redact import pseudonymize

        logger.debug("users.profile.get error for %s: %s", pseudonymize(user_id), exc)
        return ""

    profile = resp.get("profile") or {}
    return _extract_department_from_profile(profile) or (profile.get("title") or "")
