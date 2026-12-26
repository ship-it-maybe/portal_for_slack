"""Sign and verify the state passed between Slack interactions."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from django.conf import settings

_DEFAULT_MAX_AGE_SEC = 86_400

_SEP = "."


class PayloadError(ValueError):
    """The interaction state is missing, expired or invalid."""


def _sign(raw: bytes) -> str:
    key = (settings.SECRET_KEY or "").encode("utf-8")
    return hmac.new(key, raw, hashlib.sha256).hexdigest()


def encode_payload(data: dict[str, Any]) -> str:
    envelope = {"d": data, "t": int(time.time())}
    raw = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    token = base64.urlsafe_b64encode(raw).decode("ascii")
    return f"{token}{_SEP}{_sign(raw)}"


def decode_payload(value: str, *, max_age: int | None = _DEFAULT_MAX_AGE_SEC) -> dict[str, Any]:
    if not value or _SEP not in value:
        raise PayloadError("Unsigned payload")

    token, _, sig = value.rpartition(_SEP)
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise PayloadError("Malformed payload") from exc

    if not hmac.compare_digest(sig, _sign(raw)):
        raise PayloadError("Invalid payload signature")

    try:
        envelope = json.loads(raw.decode("utf-8"))
        data = envelope["d"]
        issued_at = int(envelope["t"])
    except (ValueError, KeyError, TypeError) as exc:
        raise PayloadError("Malformed payload") from exc

    if max_age is not None and time.time() - issued_at > max_age:
        raise PayloadError("Expired payload")

    return data
