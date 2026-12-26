"""Idempotent, quiet superuser bootstrap (ensure_superuser).

Key difference from stock createsuperuser: "already exists" / "env not set"
are a plain INFO and exit 0, not a CommandError (which read as a failure in
the migrate Job).
"""

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

pytestmark = pytest.mark.django_db

_USERNAME = "admin@example.com"


def test_creates_superuser_when_absent(monkeypatch, capsys):
    monkeypatch.setenv("DJANGO_SUPERUSER_USERNAME", _USERNAME)
    monkeypatch.setenv("DJANGO_SUPERUSER_EMAIL", _USERNAME)
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", "s3cret-pass")

    call_command("ensure_superuser")

    user = get_user_model()._default_manager.get(username=_USERNAME)
    assert user.is_superuser and user.is_staff
    assert "created" in capsys.readouterr().out


def test_idempotent_when_already_present(monkeypatch, capsys):
    user_model = get_user_model()
    user_model._default_manager.create_superuser(
        username=_USERNAME, email=_USERNAME, password="x"
    )
    monkeypatch.setenv("DJANGO_SUPERUSER_USERNAME", _USERNAME)
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", "s3cret-pass")

    call_command("ensure_superuser")  # must NOT raise CommandError

    assert user_model._default_manager.filter(username=_USERNAME).count() == 1
    assert "already present" in capsys.readouterr().out


def test_skips_when_env_unset(monkeypatch, capsys):
    monkeypatch.delenv("DJANGO_SUPERUSER_USERNAME", raising=False)
    monkeypatch.delenv("DJANGO_SUPERUSER_PASSWORD", raising=False)

    call_command("ensure_superuser")

    assert "skipping" in capsys.readouterr().out
    assert get_user_model()._default_manager.count() == 0


def test_refuses_template_password_from_public_env_template(monkeypatch, capsys):
    monkeypatch.setenv("DJANGO_SUPERUSER_USERNAME", _USERNAME)
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", "change-me-please")

    call_command("ensure_superuser")

    assert get_user_model()._default_manager.count() == 0
    assert "template" in capsys.readouterr().out.lower()
