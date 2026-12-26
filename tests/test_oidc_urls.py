"""OIDC routes (dex): callback strictly WITHOUT a trailing slash.

dex checks redirect_uri with an exact match; the registered canonical value
is https://…/oidc/callback. The library's include("mozilla_django_oidc.urls")
produced ^callback/$ (with a slash) → "Unregistered redirect_uri", so the
routes are declared explicitly in core/urls.py. Route names must match the
library's — mozilla-django-oidc builds redirect_uri via reverse().

The routes are conditional (settings.OIDC_ENABLED is evaluated at
core.urls import time), so the URLconf is reloaded under override_settings.
No DB needed.
"""

import importlib

from django.test import override_settings
from django.urls import clear_url_caches, reverse

import core.urls


def _reload_urlconf():
    importlib.reload(core.urls)
    clear_url_caches()


def test_oidc_callback_has_no_trailing_slash():
    try:
        with override_settings(OIDC_ENABLED=True):
            _reload_urlconf()
            # dex canonical form — no slash; reverse must produce exactly this.
            assert reverse("oidc_authentication_callback") == "/oidc/callback"
            # The other routes — with a slash, library-standard names.
            assert reverse("oidc_authentication_init") == "/oidc/authenticate/"
            assert reverse("oidc_logout") == "/oidc/logout/"
    finally:
        # Restore the URLconf to the test environment's state (OIDC disabled),
        # so it doesn't affect neighboring tests.
        _reload_urlconf()
