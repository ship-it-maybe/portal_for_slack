"""Reject incomplete OIDC configuration at startup."""

from __future__ import annotations

import importlib.util
import logging
import os
from unittest import mock

import pytest
from django.core.exceptions import ImproperlyConfigured

import core.settings.django as _live_settings

_SETTINGS_PATH = _live_settings.__file__

_FULL_OIDC_ENV = {
    "OIDC_RP_CLIENT_ID": "dummy-client",
    "OIDC_RP_CLIENT_SECRET": "dummy-secret",
    "OIDC_OP_AUTHORIZATION_ENDPOINT": "https://dex.example/auth",
    "OIDC_OP_TOKEN_ENDPOINT": "https://dex.example/token",
    "OIDC_OP_USER_ENDPOINT": "https://dex.example/userinfo",
    "OIDC_OP_JWKS_ENDPOINT": "https://dex.example/keys",
    "OIDC_OP_ISSUER": "https://dex.example",
}


def _exec_settings(env: dict[str, str]):
    """Fresh execution of the settings module under environment `env` (raise → propagates)."""
    with mock.patch.dict(os.environ, env, clear=True):
        spec = importlib.util.spec_from_file_location("_probe_settings", _SETTINGS_PATH)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def test_oidc_disabled_without_client_id_no_endpoints_required():
    mod = _exec_settings({})
    assert mod.OIDC_ENABLED is False
    assert mod.ADMIN_SSO_LOGIN_URL == ""


def test_oidc_client_id_without_endpoints_fails_fast():
    with pytest.raises(ImproperlyConfigured) as excinfo:
        _exec_settings({"OIDC_RP_CLIENT_ID": "dummy-client"})
    message = str(excinfo.value)
    # All five missing keys are listed + a hint about discovery.
    for key in (
        "OIDC_OP_AUTHORIZATION_ENDPOINT",
        "OIDC_OP_TOKEN_ENDPOINT",
        "OIDC_OP_USER_ENDPOINT",
        "OIDC_OP_JWKS_ENDPOINT",
        "OIDC_OP_ISSUER",
    ):
        assert key in message
    assert ".well-known/openid-configuration" in message


def test_oidc_partial_endpoints_lists_only_missing():
    env = dict(_FULL_OIDC_ENV)
    env["OIDC_OP_TOKEN_ENDPOINT"] = ""
    env["OIDC_OP_JWKS_ENDPOINT"] = "   "  # whitespace == not set
    with pytest.raises(ImproperlyConfigured) as excinfo:
        _exec_settings(env)
    message = str(excinfo.value)
    assert "OIDC_OP_TOKEN_ENDPOINT" in message
    assert "OIDC_OP_JWKS_ENDPOINT" in message
    assert "OIDC_OP_AUTHORIZATION_ENDPOINT" not in message
    assert "OIDC_OP_USER_ENDPOINT" not in message


def test_oidc_full_config_passes():
    mod = _exec_settings(dict(_FULL_OIDC_ENV))
    assert mod.OIDC_ENABLED is True
    assert mod.OIDC_OP_AUTHORIZATION_ENDPOINT == "https://dex.example/auth"
    assert mod.OIDC_OP_ISSUER == "https://dex.example"
    assert mod.ADMIN_SSO_LOGIN_URL == "/oidc/authenticate/"


def test_oidc_issuer_derived_from_endpoints_when_unset(caplog, monkeypatch):
    env = dict(_FULL_OIDC_ENV)
    del env["OIDC_OP_ISSUER"]
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    with caplog.at_level("WARNING", logger="support_comms"):
        mod = _exec_settings(env)
    assert mod.OIDC_OP_ISSUER == "https://dex.example"
    assert any(
        "OIDC_OP_ISSUER" in r.getMessage() and "derived" in r.getMessage()
        for r in caplog.records
    )


def test_oidc_issuer_derivation_ignores_path_and_query():
    # Only scheme://host[:port] counts — endpoints legitimately differ by
    # path (/auth vs /token) and dex may add query strings.
    env = dict(_FULL_OIDC_ENV)
    del env["OIDC_OP_ISSUER"]
    env["OIDC_OP_AUTHORIZATION_ENDPOINT"] = "https://dex.example/auth?prompt=login"
    mod = _exec_settings(env)
    assert mod.OIDC_OP_ISSUER == "https://dex.example"


def test_oidc_explicit_issuer_is_not_overridden_by_derivation(caplog, monkeypatch):
    # An explicitly set OIDC_OP_ISSUER wins outright — no derivation attempt,
    # no warning noise.
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    with caplog.at_level("WARNING", logger="support_comms"):
        mod = _exec_settings(dict(_FULL_OIDC_ENV))
    assert mod.OIDC_OP_ISSUER == "https://dex.example"
    assert not any("OIDC_OP_ISSUER" in r.getMessage() for r in caplog.records)


def test_oidc_issuer_derivation_fails_closed_on_disagreeing_origins():
    # Token/authorization endpoints on different origins is not a standard
    # single-provider setup — ambiguous, so we don't guess: fall through to
    # the regular missing-var fail-fast instead of picking one arbitrarily.
    env = dict(_FULL_OIDC_ENV)
    del env["OIDC_OP_ISSUER"]
    env["OIDC_OP_TOKEN_ENDPOINT"] = "https://other-dex.example/token"
    with pytest.raises(ImproperlyConfigured) as excinfo:
        _exec_settings(env)
    assert "OIDC_OP_ISSUER" in str(excinfo.value)


def test_oidc_issuer_derivation_fails_closed_when_endpoints_also_missing():
    # No endpoints to derive from either — same fail-fast as before, message
    # still names OIDC_OP_ISSUER among the missing keys.
    with pytest.raises(ImproperlyConfigured) as excinfo:
        _exec_settings({"OIDC_RP_CLIENT_ID": "dummy-client"})
    assert "OIDC_OP_ISSUER" in str(excinfo.value)
