"""private_metadata signature and freshness (HMAC + TTL)."""

import base64
import json
import time

import pytest

from core.services.payload import PayloadError, decode_payload, encode_payload


def test_roundtrip_unicode():
    data = {"request_id": 7, "q": "как быть с «ёлочкой»?", "flag": True}
    assert decode_payload(encode_payload(data)) == data


def test_unsigned_payload_rejected():
    # Old format (plain base64 JSON, no ".sig") is no longer accepted.
    raw = base64.urlsafe_b64encode(json.dumps({"request_id": 1}).encode()).decode()
    with pytest.raises(PayloadError):
        decode_payload(raw)


def test_tampered_body_rejected():
    token = encode_payload({"request_id": 1})
    _, _, sig = token.rpartition(".")
    # Swap the body for a different request_id but keep the old signature.
    forged_raw = json.dumps(
        {"d": {"request_id": 999}, "t": int(time.time())}, separators=(",", ":")
    ).encode()
    forged = base64.urlsafe_b64encode(forged_raw).decode() + "." + sig
    with pytest.raises(PayloadError):
        decode_payload(forged)


def test_wrong_secret_rejected(settings):
    token = encode_payload({"request_id": 1})
    settings.SECRET_KEY = "totally-different-secret"
    with pytest.raises(PayloadError):
        decode_payload(token)


def test_expired_payload_rejected():
    token = encode_payload({"request_id": 1})
    # max_age in the past → any token is "expired".
    with pytest.raises(PayloadError):
        decode_payload(token, max_age=-1)


def test_fresh_payload_accepted_within_ttl():
    token = encode_payload({"request_id": 42})
    assert decode_payload(token, max_age=3600) == {"request_id": 42}
