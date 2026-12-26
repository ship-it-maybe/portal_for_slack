"""Fail-closed host and secret validation with secure defaults.

Execute the settings module in an isolated namespace under controlled
environments. Hardening activates when debug is explicitly false or production
mode is selected, and only an explicit insecure-development flag disables it.
A completely absent environment remains importable for framework discovery.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from unittest import mock

import pytest
from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError

import core.settings.django as _live_settings

_SETTINGS_PATH = _live_settings.__file__

# A generated-strength key used by tests that are not themselves probing the
# secret entropy boundary.
_STRONG_SECRET_KEY = "bQCV6Ho9NpeLnHKe0fjY48LcySkF5ZMDpwp8WAVxdAE"


def _exec_settings(env: dict[str, str]):
    """Execute a fresh settings module under the supplied environment."""
    with mock.patch.dict(os.environ, env, clear=True):
        spec = importlib.util.spec_from_file_location("_probe_settings", _SETTINGS_PATH)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def test_import_with_no_env_at_all_does_not_crash():
    # Framework discovery may import settings before test environment setup, so
    # an entirely absent environment must remain valid.
    mod = _exec_settings({})
    assert mod.IS_PROD is False
    assert mod.ALLOWED_HOSTS == ["localhost", "127.0.0.1"]
    assert "*" not in mod.ALLOWED_HOSTS
    assert getattr(mod, "SESSION_COOKIE_SECURE", False) is False


def test_debug_true_disables_hardening_for_local_dev():
    mod = _exec_settings({"DEBUG": "True"})  # equivalent to a local development environment
    assert mod.IS_PROD is False
    assert mod.ALLOWED_HOSTS == ["localhost", "127.0.0.1"]
    assert getattr(mod, "SESSION_COOKIE_SECURE", False) is False


def test_hardening_enabled_when_debug_explicitly_false():
    # The public template explicitly disables debug, which must be sufficient to
    # enable secure cookies and response protections.
    mod = _exec_settings(
        {"DEBUG": "False", "SECRET_KEY": _STRONG_SECRET_KEY, "ALLOWED_HOSTS": "example.com"}
    )
    assert mod.IS_PROD is True
    assert mod.SESSION_COOKIE_SECURE is True
    assert mod.CSRF_COOKIE_SECURE is True
    assert mod.SECURE_CONTENT_TYPE_NOSNIFF is True


def test_prod_requires_explicit_allowed_hosts():
    with pytest.raises(RuntimeError, match="ALLOWED_HOSTS"):
        _exec_settings({"DEBUG": "False", "SECRET_KEY": _STRONG_SECRET_KEY})


def test_prod_rejects_wildcard_allowed_hosts():
    with pytest.raises(RuntimeError, match="ALLOWED_HOSTS"):
        _exec_settings(
            {"DEBUG": "False", "SECRET_KEY": _STRONG_SECRET_KEY, "ALLOWED_HOSTS": "*"}
        )


def test_prod_ok_with_explicit_host():
    mod = _exec_settings(
        {
            "DEBUG": "False",
            "SECRET_KEY": _STRONG_SECRET_KEY,
            "ALLOWED_HOSTS": "portal-for-slack.example.com",
        }
    )
    assert mod.ALLOWED_HOSTS == ["portal-for-slack.example.com"]


def test_prod_still_fails_fast_on_default_secret_key():
    # Preserve the existing default-secret rejection.
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        _exec_settings({"DEBUG": "False", "ALLOWED_HOSTS": "h.example"})


def test_prod_fails_fast_on_public_template_secret_key():
    # Reject known template markers rather than only one exact default string.
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        _exec_settings(
            {
                "DEBUG": "False",
                "SECRET_KEY": "change-me-please-generate-a-real-secret",
                "ALLOWED_HOSTS": "h.example",
            }
        )


def test_prod_ok_with_secret_key_not_matching_template_markers():
    # A strong key with a development-like prefix is valid when it contains no
    # specific placeholder marker and satisfies entropy requirements.
    key = "dev-flavored-real-Key_9f8a7b6c3e1d5f7A2b4C6"
    mod = _exec_settings(
        {
            "DEBUG": "False",
            "SECRET_KEY": key,
            "ALLOWED_HOSTS": "h.example",
        }
    )
    assert mod.SECRET_KEY == key


def test_config_app_env_prod_forces_hardening_even_in_debug():
    # Explicit production mode takes precedence over an accidental debug flag.
    mod = _exec_settings(
        {
            "DEBUG": "True",
            "CONFIG_APP_ENV": "prod",
            "SECRET_KEY": _STRONG_SECRET_KEY,
            "ALLOWED_HOSTS": "h.example",
        }
    )
    assert mod.IS_PROD is True


def test_dev_insecure_disables_hardening_even_with_config_app_env_prod():
    # The troubleshooting escape hatch overrides production checks completely.
    mod = _exec_settings(
        {"DEBUG": "False", "CONFIG_APP_ENV": "prod", "DEV_INSECURE": "1"}
    )
    assert mod.IS_PROD is False


def test_ssl_redirect_skipped_for_loopback_only_hosts():
    # Local compose uses plain HTTP, so loopback-only deployments retain secure
    # cookies without redirecting to an unavailable TLS port.
    mod = _exec_settings(
        {
            "DEBUG": "False",
            "SECRET_KEY": _STRONG_SECRET_KEY,
            "ALLOWED_HOSTS": "localhost,127.0.0.1,admin",
        }
    )
    assert mod.IS_PROD is True
    assert mod.SESSION_COOKIE_SECURE is True
    assert getattr(mod, "SECURE_SSL_REDIRECT", False) is False


def test_ssl_redirect_and_hsts_enabled_for_real_hostname():
    mod = _exec_settings(
        {
            "DEBUG": "False",
            "SECRET_KEY": _STRONG_SECRET_KEY,
            "ALLOWED_HOSTS": "portal-for-slack.example.com",
        }
    )
    assert mod.SECURE_SSL_REDIRECT is True
    assert mod.SECURE_HSTS_SECONDS == 31536000
    # kubelet probes hit HTTP on the pod IP without the gateway's Host header —
    # exemptions keep direct pod probes from being redirected
    assert mod.SECURE_REDIRECT_EXEMPT == [r"^healthz$", r"^readyz$"]


def test_whitenoise_middleware_right_after_security_middleware():
    # WhiteNoise must follow Django's security middleware.
    mod = _exec_settings({"DEBUG": "True"})
    idx = mod.MIDDLEWARE.index("django.middleware.security.SecurityMiddleware")
    assert mod.MIDDLEWARE[idx + 1] == "whitenoise.middleware.WhiteNoiseMiddleware"


def test_wsgi_application_importable():
    # Smoke-test the WSGI import used by the application server.
    import importlib

    wsgi = importlib.import_module("core.wsgi")
    assert wsgi.application is not None


def test_password_validators_cover_common_numeric_and_similarity():
    from django.conf import settings

    names = {v["NAME"].rsplit(".", 1)[-1] for v in settings.AUTH_PASSWORD_VALIDATORS}
    assert names == {
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
        "UserAttributeSimilarityValidator",
    }


def test_weak_password_rejected_by_validators():
    # Reject a common numeric password despite satisfying minimum length.
    with pytest.raises(ValidationError):
        password_validation.validate_password("12345678")


def test_strong_passphrase_still_accepted_by_validators():
    # Preserve acceptance of the suite's representative strong passphrase.
    password_validation.validate_password("correct-horse-battery-staple")


def test_prod_warns_but_does_not_reject_short_secret_key(caplog, monkeypatch):
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    with caplog.at_level("WARNING", logger="support_comms"):
        mod = _exec_settings(
            {"DEBUG": "False", "SECRET_KEY": "real-key", "ALLOWED_HOSTS": "h.example"}
        )
    assert mod.SECRET_KEY == "real-key"
    assert any("SECRET_KEY" in r.getMessage() for r in caplog.records)


def test_prod_weak_secret_key_warning_mentions_generate_command(caplog, monkeypatch):
    # The warning should give a ready-to-run generation command, not just
    # "too weak" — a self-hoster isn't expected to know `secrets.token_urlsafe`.
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    with caplog.at_level("WARNING", logger="support_comms"):
        _exec_settings(
            {"DEBUG": "False", "SECRET_KEY": "real-key", "ALLOWED_HOSTS": "h.example"}
        )
    assert any("secrets.token_urlsafe" in r.getMessage() for r in caplog.records)


def test_prod_warns_but_does_not_reject_long_low_variety_secret_key(caplog, monkeypatch):
    # A long but uniform string (lowercase letters only) — not a random key,
    # but a phrase/sentence. len() >= 43, but < 3 character classes.
    key = "this-is-a-sentence-not-a-real-secret-key-at-all"
    assert len(key) >= 43  # sanity: this test is about variety, not length
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    with caplog.at_level("WARNING", logger="support_comms"):
        mod = _exec_settings(
            {"DEBUG": "False", "SECRET_KEY": key, "ALLOWED_HOSTS": "h.example"}
        )
    assert mod.SECRET_KEY == key
    assert any("SECRET_KEY" in r.getMessage() for r in caplog.records)


def test_prod_accepts_key_at_exact_minimum_length(caplog, monkeypatch):
    # Boundary: exactly 43 characters (secrets.token_urlsafe(32)), with
    # sufficient character-class variety — must pass, not just "long enough
    # with margin", and without a warning (the key is genuinely strong, not
    # merely let through).
    key = _STRONG_SECRET_KEY
    assert len(key) == 43  # sanity: this test is about the boundary
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    with caplog.at_level("WARNING", logger="support_comms"):
        mod = _exec_settings(
            {"DEBUG": "False", "SECRET_KEY": key, "ALLOWED_HOSTS": "h.example"}
        )
    assert mod.SECRET_KEY == key
    assert not any("SECRET_KEY" in r.getMessage() for r in caplog.records)


def test_prod_warns_but_does_not_reject_key_one_char_under_minimum_length(caplog, monkeypatch):
    key = _STRONG_SECRET_KEY[:-1]
    assert len(key) == 42
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    with caplog.at_level("WARNING", logger="support_comms"):
        mod = _exec_settings(
            {"DEBUG": "False", "SECRET_KEY": key, "ALLOWED_HOSTS": "h.example"}
        )
    assert mod.SECRET_KEY == key
    assert any("SECRET_KEY" in r.getMessage() for r in caplog.records)


def test_prod_warns_but_does_not_reject_hex_secret_key(caplog, monkeypatch):
    key = "0123456789abcdef" * 4
    assert len(key) == 64  # length is ample; only the variety is short
    monkeypatch.setattr(logging.getLogger("support_comms"), "propagate", True)
    with caplog.at_level("WARNING", logger="support_comms"):
        mod = _exec_settings(
            {"DEBUG": "False", "SECRET_KEY": key, "ALLOWED_HOSTS": "h.example"}
        )
    assert mod.SECRET_KEY == key
    assert any("SECRET_KEY" in r.getMessage() for r in caplog.records)


def test_public_env_template_does_not_recommend_a_key_the_check_rejects():
    """Guards the template itself: the generator command it hands the reader
    must produce a key the startup check accepts."""
    from pathlib import Path

    template = Path(__file__).resolve().parents[1] / ".env.template"
    body = template.read_text(encoding="utf-8")
    assert "secrets.token_urlsafe" in body
    for line in body.splitlines():
        stripped = line.lstrip("# ").strip()
        assert not stripped.startswith("openssl rand -hex"), (
            f"template recommends a key the check rejects: {line!r}"
        )


def test_clean_clone_defaults_to_english():
    """The public README promises English out of the box. A self-hoster who
    runs the image with no environment at all — docker run, a bare-metal unit,
    a k8s configmap without these keys — must get the language the README
    advertises, not the language of the deployment this code grew up in."""
    mod = _exec_settings({})
    assert mod.LANGUAGE_CODE.split("-")[0] == "en"

    import importlib.util
    from pathlib import Path
    from unittest import mock

    support_comms_path = Path(_SETTINGS_PATH).parent / "support_comms.py"
    with mock.patch.dict(os.environ, {}, clear=True):
        spec = importlib.util.spec_from_file_location("_probe_sc", support_comms_path)
        assert spec and spec.loader
        sc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sc)
    assert sc.BOT_LANGUAGE == "en"
