"""Exercise real process imports before the test runner has loaded any handlers."""

import os
from pathlib import Path
import subprocess
import sys


def test_celery_starts_offline_and_only_the_bolt_entrypoint_registers_listeners():
    # Import order matters here. A loaded bolt package masks startup side effects.
    result = subprocess.run(
        [sys.executable, "-c", """
import runpy
import sys
from unittest.mock import patch

import django
from slack_bolt import App
from slack_sdk.web import WebClient

with (
    patch("dotenv.load_dotenv"),
    patch.object(WebClient, "api_call", side_effect=AssertionError("unexpected Slack call")),
    patch.object(WebClient, "auth_test") as auth,
):
    auth.return_value = {"ok": True, "user_id": "UBOT", "team_id": "TTEST", "bot_id": "BTEST"}
    django.setup()
    from core.celery import application
    application.autodiscover_tasks(force=True)
    assert "core.tasks.refresh_resolution_cards_tick" in application.tasks
    auth.assert_not_called()
    assert "bolt.app" not in sys.modules

    with (
        patch("slack_bolt.adapter.socket_mode.SocketModeHandler") as handler,
        patch("core.health.run_health_server"),
        patch("core.slack_diagnostics.observe_socket"),
    ):
        runpy.run_path("run.py", run_name="__main__")
        handler.assert_called_once()
        app = handler.call_args.args[0]
        assert isinstance(app, App) and app._listeners
        handler.return_value.start.assert_called_once_with()
"""],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "SLACK_OAUTH_TOKEN": "offline-bot",
            "SLACK_APP_TOKEN": "offline-app",
            "DJANGO_SETTINGS_MODULE": "core.settings.test",
        },
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stderr
