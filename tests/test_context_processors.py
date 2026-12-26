"""admin_sso context processor — the corporate-login URL for login.html."""

from django.test import override_settings

from core.context_processors import admin_sso


def test_sso_empty_by_default():
    with override_settings(ADMIN_SSO_LOGIN_URL=""):
        assert admin_sso(None) == {"sso_login_url": ""}


def test_sso_returns_url_when_set():
    with override_settings(ADMIN_SSO_LOGIN_URL="/oauth2/start"):
        assert admin_sso(None) == {"sso_login_url": "/oauth2/start"}
