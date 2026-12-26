"""Admin localization contracts for language settings, branding, and catalogs."""

import importlib.util
import os
from unittest import mock

import pytest
import core.admin  # noqa: F401  — importing registers admin.site branding
import core.settings.django as _live_django_settings
from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse
from django.utils.translation import activate, deactivate, gettext


def _exec_settings_module(env: dict[str, str]):
    """Execute the Django settings module under a fresh environment without mutating live settings."""
    with mock.patch.dict(os.environ, env, clear=True):
        spec = importlib.util.spec_from_file_location(
            "_probe_settings_language", _live_django_settings.__file__
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def test_i18n_is_enabled():
    assert settings.USE_I18N is True


def test_language_code_defaults_to_english_without_admin_language_env():
    mod = _exec_settings_module({})
    assert mod.LANGUAGE_CODE == "en-us"


def test_language_code_respects_admin_language_env():
    """The environment variable wins over the code default — in both
    directions. A public deployment keeps the English default; a
    Russian-speaking one sets ADMIN_LANGUAGE=ru-ru explicitly and gets
    Russian, the same way it sets BOT_LANGUAGE=ru."""
    assert _exec_settings_module({"ADMIN_LANGUAGE": "en"}).LANGUAGE_CODE == "en"
    assert _exec_settings_module({"ADMIN_LANGUAGE": "ru-ru"}).LANGUAGE_CODE == "ru-ru"


def test_admin_language_unknown_code_raises_clear_error():
    """Reject an unknown ADMIN_LANGUAGE with a clear configuration error before Django attempts catalog loading."""
    from django.core.exceptions import ImproperlyConfigured

    with pytest.raises(ImproperlyConfigured, match="ADMIN_LANGUAGE"):
        _exec_settings_module({"ADMIN_LANGUAGE": "zz"})


def test_admin_language_unsupported_but_valid_looking_code_raises():
    """Reject a valid-looking but unsupported locale instead of silently falling back to English."""
    from django.core.exceptions import ImproperlyConfigured

    with pytest.raises(ImproperlyConfigured, match="ADMIN_LANGUAGE"):
        _exec_settings_module({"ADMIN_LANGUAGE": "de"})


def test_admin_language_error_lists_supported_codes():
    from django.core.exceptions import ImproperlyConfigured

    with pytest.raises(ImproperlyConfigured, match="ru.*en|en.*ru"):
        _exec_settings_module({"ADMIN_LANGUAGE": "zz"})


def test_admin_language_regional_variant_of_supported_code_is_ok():
    """Accept regional variants of supported base languages, such as ru-ru and en-us."""
    mod = _exec_settings_module({"ADMIN_LANGUAGE": "en-us"})
    assert mod.LANGUAGE_CODE == "en-us"


def test_time_zone_storage_is_utc():
    # Store timestamps in UTC; SLA calculations apply the team timezone separately.
    assert settings.TIME_ZONE == "UTC"
    assert settings.USE_TZ is True


def test_admin_branding():
    # Product branding is Portal, with the for Slack title; deployment names are separate.
    assert admin.site.site_header == "Portal"
    assert admin.site.site_title == "Portal for Slack"
    assert admin.site.index_title == ""


def test_msgid_save_translates_to_save_not_save_name():
    """The Russian catalog must distinguish the generic Save action from Save name.

    A copied translation once labeled every Django admin save button as Save name.
    The rename action must retain that separate translation.
    """
    activate("ru")
    try:
        assert gettext("Save") == "Сохранить"
        assert gettext("Save name") == "Сохранить имя"
    finally:
        deactivate()


@pytest.mark.django_db
def test_admin_change_form_save_button_says_save_not_save_name():
    """Verify the corrected Save translation on an actual BotSettings change form, not only through catalog lookup."""
    from core.models import BotSettings

    su = User.objects.create_superuser("su", "su@example.org", "x")
    settings_obj = BotSettings.load()  # The migration-seeded singleton uses pk=1.

    c = Client()
    c.force_login(su)
    # Ask for Russian explicitly: LocaleMiddleware picks the language per
    # request, and the code default is English (what a clean clone gets).
    # This test is about the quality of the Russian translation, so it has to
    # request Russian rather than rely on whatever the fallback happens to be.
    resp = c.get(
        reverse("admin:core_botsettings_change", args=[settings_obj.pk]),
        headers={"accept-language": "ru"},
    )
    body = resp.content.decode("utf-8")

    assert 'value="Сохранить" class="default" name="_save"' in body
    assert 'value="Сохранить имя"' not in body


def test_first_run_and_sso_fallback_strings_are_translated():
    """Keep first-run and SSO fallback message IDs translated in the Russian catalog."""
    activate("ru")
    try:
        for msgid in (
            "Create the first admin account",
            "Create an account with full administrator access. This setup page is available "
            "only while no superuser account exists.",
            "Create account and log in",
            "Single sign-on is not configured on this instance — ask your IT "
            "team to set it up. See <code>docs/SSO_OIDC.md</code>.",
            "Sign in with SSO",
        ):
            translated = gettext(msgid)
            assert translated != msgid, f"Missing Russian translation for {msgid!r}"
    finally:
        deactivate()


def test_duty_page_strings_are_translated_not_left_in_english():
    """Keep the complete duty-page UI message set translated in Russian.

    This prevents newly added labels and validation errors from silently rendering in English."""
    activate("ru")
    try:
        for msgid in (
            "Enable",
            "Disable",
            "Name cannot be empty.",
            "Could not save the duty officer: %(error)s",
            "Saved.",
            "active",
            "inactive",
        ):
            translated = gettext(msgid)
            assert translated != msgid, f"Missing Russian translation for {msgid!r}"
    finally:
        deactivate()


def test_admin_validation_and_placeholder_msgids_are_english_not_russian():
    """Use English as the base message ID for admin validation and duty placeholders.

    Russian remains a real catalog translation so English operators never receive an untranslated Russian literal."""
    activate("ru")
    try:
        assert gettext("Enter an email address.") == "Введите адрес электронной почты."
        assert (
            gettext("An employee with this email address already exists.")
            == "Сотрудник с таким адресом электронной почты уже существует."
        )
        assert gettext("E.g. Jane Doe") == "Например, Анна Иванова"
    finally:
        deactivate()

    # The English locale returns the message ID, which is now valid English rather than
    # an untranslated Russian literal.
    activate("en")
    try:
        assert gettext("Enter an email address.") == "Enter an email address."
        assert (
            gettext("An employee with this email address already exists.")
            == "An employee with this email address already exists."
        )
        assert gettext("E.g. Jane Doe") == "E.g. Jane Doe"
    finally:
        deactivate()


def test_admin_fieldset_descriptions_are_translated():
    """A description wrapped in gettext but absent from the catalog renders as
    the English msgid — the admin looks half-translated and, worse, looks like
    the language setting itself is broken. That is exactly how the missing
    translation for the language section was reported."""
    from django.contrib import admin as dj_admin

    untranslated = []
    activate("ru")
    try:
        for model_admin in dj_admin.site._registry.values():
            for _title, opts in model_admin.fieldsets or ():
                description = opts.get("description")
                if not description:
                    continue
                text = str(description)
                # Russian msgids legitimately equal their translation;
                # only English ones can be missing from the catalog.
                is_russian = any("а" <= ch.lower() <= "я" for ch in text)
                if not is_russian and gettext(text) == text:
                    untranslated.append((model_admin.__class__.__name__, text[:60]))
    finally:
        deactivate()

    assert untranslated == [], f"admin descriptions without a Russian translation: {untranslated}"
