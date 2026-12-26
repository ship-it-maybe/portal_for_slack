"""The SSO login button on the login page: a clear fallback when OIDC isn't
configured, instead of a button that leads nowhere.

Before this change, `{% if sso_login_url %}` simply rendered nothing — a
self-hoster had no way to know SSO existed as an option or where to read up
on enabling it. Now a hint with a link to docs/SSO_OIDC.md takes the
button's place.

Evidence: core/templates/admin/login.html, docs/SSO_OIDC.md.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from django.contrib.auth.models import User
from django.test import Client, override_settings
from django.urls import reverse

pytestmark = pytest.mark.django_db

REPO_ROOT = Path(__file__).resolve().parent.parent
SSO_DOC_LINK_TARGET = "docs/SSO_OIDC.md"


def _login_url() -> str:
    return reverse("admin:login")


# NB: "Sign in with SSO" (without a link) also appears in a design-rationale
# CSS comment inside <style> (see login.html) — that bare substring proves
# nothing about the visible button. Check the actual link markup instead.
_SSO_LINK_MARKUP = 'class="scb-sso-btn"'


@override_settings(ADMIN_SSO_LOGIN_URL="")
def test_sso_hint_shown_when_not_configured():
    # Language-independent check (class + doc link) — the text itself is
    # translated to ru by default (LANGUAGE_CODE=ru-ru), see
    # test_localization.py::test_first_run_and_sso_fallback_strings_are_translated
    # for the check of the specific translation.
    User.objects.create_superuser("admin", "admin@example.com", "x")

    c = Client()
    resp = c.get(_login_url())
    body = resp.content.decode("utf-8")

    assert _SSO_LINK_MARKUP not in body
    assert SSO_DOC_LINK_TARGET in body
    assert "scb-sso-hint" in body
    # Not just the HTML string — the link itself must point at a file that
    # actually exists in the snapshot, so a self-hoster doesn't get a 404 on
    # their own login page.
    assert (REPO_ROOT / SSO_DOC_LINK_TARGET).is_file(), (
        f"The sign-in page links to a missing file {SSO_DOC_LINK_TARGET}"
    )


@override_settings(ADMIN_SSO_LOGIN_URL="/oidc/authenticate/")
def test_sso_button_shown_when_configured():
    User.objects.create_superuser("admin", "admin@example.com", "x")

    c = Client()
    resp = c.get(_login_url())
    body = resp.content.decode("utf-8")

    assert _SSO_LINK_MARKUP in body
    assert 'href="/oidc/authenticate/"' in body
    assert "docs/SSO_OIDC.md" not in body


@override_settings(ADMIN_SSO_LOGIN_URL="/oidc/authenticate/")
def test_sso_button_label_is_neutral_not_corporate_brand():
    """The SSO login button label must not contain a hardcoded organization
    brand — every self-hoster used to get someone else's brand on their own
    login page. It now renders neutral `gettext` text, "Sign in with SSO"
    (translated to Russian in the ru catalog).

    Only positive behavior is checked here — that the neutral text is what
    renders (the old literal we're guarding against is intentionally not
    copied into this test)."""
    User.objects.create_superuser("admin", "admin@example.com", "x")

    c = Client()
    # Ask for Russian explicitly: the code default is English, the language a
    # clean clone gets. The point of this test is that the Russian rendering
    # carries a translated label rather than a brand name.
    resp = c.get(_login_url(), headers={"accept-language": "ru"})
    body = resp.content.decode("utf-8")

    assert "Вход через SSO" in body


@override_settings(ADMIN_SSO_LOGIN_URL="")
def test_sso_hint_hidden_during_first_run_to_avoid_clutter():
    # Fresh database: priority goes to the first-run form; the SSO hint here
    # is just noise ("one more block" on an already key-decision screen).
    c = Client()
    resp = c.get(_login_url())
    body = resp.content.decode("utf-8")

    assert "docs/SSO_OIDC.md" not in body
    assert reverse("admin_first_run").encode() in resp.content
