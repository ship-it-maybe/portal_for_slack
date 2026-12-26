"""Pseudonymize Slack identities in application logs."""

from __future__ import annotations

import hashlib
import hmac

from django.conf import settings


def pseudonymize(value: str | None) -> str:
    """Return a stable identifier for correlating events across log entries."""
    if not value:
        return "-"
    key = (settings.SECRET_KEY or "").encode("utf-8")
    digest = hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()[:8]
    return f"~{digest}"
