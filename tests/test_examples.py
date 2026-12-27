"""Contracts for examples that people copy from the documentation or the admin."""

import csv
import io
import os
from pathlib import Path
import subprocess
import sys

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def test_routing_example_uses_supported_outcomes():
    from core.services.intake_import import EXAMPLE_CSV

    rows = csv.DictReader(io.StringIO(EXAMPLE_CSV))
    assert rows.fieldnames == [
        "path_name", "path_description", "zone_name", "outcome_type", "role_or_channel", "template_text",
    ]
    assert {(r["outcome_type"], r["role_or_channel"]) for r in rows} == {
        ("stub_link", "C0123ABCDEF"), ("duty_ping", "it-oncall"), ("duty_ping", "hr-oncall"),
    }


def test_roster_migration_includes_a_role_example():
    text = (ROOT / "core/migrations/0027_duty_roster.py").read_text(encoding="utf-8")
    assert "sos" in text


def test_slack_user_agent_uses_the_app_name(monkeypatch):
    from core.slack_client import build_slack_client

    monkeypatch.setenv("SLACK_APP_NAME", "portal-test")
    client = build_slack_client()
    assert "portal-test" in client.headers["User-Agent"]
    assert "unknown" not in client.headers["User-Agent"]


def test_init_creates_local_secrets_once_without_printing_them(tmp_path):
    script = tmp_path / "examples/init_env.py"
    script.parent.mkdir()
    script.write_bytes((ROOT / "examples/init_env.py").read_bytes())
    (tmp_path / ".env.template").write_bytes((ROOT / ".env.template").read_bytes())
    env = tmp_path / ".env"
    result = subprocess.run([sys.executable, str(script)], check=True, capture_output=True, text=True)
    original = env.read_bytes()
    values = dotenv_values(env, interpolate=False)
    secrets = {values[key] for key in ("SECRET_KEY", "DB_PASSWORD", "REDIS_PASSWORD")}
    assert len(secrets) == 3
    assert all(s and len(s) >= 43 and s not in result.stdout + result.stderr for s in secrets)
    assert not values["SLACK_APP_TOKEN"] and not values["SLACK_OAUTH_TOKEN"]
    if os.name != "nt":
        assert env.stat().st_mode & 0o077 == 0
    again = subprocess.run([sys.executable, str(script)], capture_output=True)
    assert again.returncode != 0 and env.read_bytes() == original


def test_setup_errors_follow_the_admin_language():
    import pytest
    from django.utils.translation import override

    from core.services.duty.roster_import import _parse_date
    from core.services.hhmm import parse_hhmm

    for language, date_hint, time_hint in (
        ("en", "YYYY-MM-DD", "HH:MM"),
        ("ru", "ГГГГ-ММ-ДД", "ЧЧ:ММ"),
    ):
        with override(language):
            with pytest.raises(ValueError, match=date_hint):
                _parse_date("31/31")
            with pytest.raises(ValueError, match=time_hint):
                parse_hhmm("29:00")
