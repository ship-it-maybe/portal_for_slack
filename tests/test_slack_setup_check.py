"""Unit tests for the `core.services.slack_setup_check` service with a mocked
`core.slack_client.slack_client` (pattern follows `tests/test_ops_notify.py`:
MagicMock + SlackApiError, no real network calls).
"""

from unittest.mock import patch

import pytest
from slack_sdk.errors import SlackApiError

from core.services.slack_setup_check import run_connectivity_check

pytestmark = pytest.mark.django_db


@patch("core.slack_client.slack_client")
def test_connectivity_check_happy_path(mock_client):
    mock_client.auth_test.return_value = {"user": "portal-for-slack", "team": "Example Workspace"}
    mock_client.conversations_info.return_value = {
        "channel": {"name": "team-internal", "is_member": True}
    }

    result = run_connectivity_check("C123")

    assert result.ok is True
    assert result.auth_ok is True
    assert "portal-for-slack" in result.auth_message
    assert result.channel_ok is True
    assert "team-internal" in result.channel_message
    assert "приглашён" in result.channel_message


@patch("core.slack_client.slack_client")
def test_connectivity_check_invalid_token(mock_client):
    mock_client.auth_test.side_effect = SlackApiError("boom", {"error": "invalid_auth"})

    result = run_connectivity_check("C123")

    assert result.ok is False
    assert result.auth_ok is False
    assert "SLACK_OAUTH_TOKEN" in result.auth_message
    # The channel check must not run blindly if the token check failed.
    mock_client.conversations_info.assert_not_called()
    assert "токен" in result.channel_message.lower()


@patch("core.slack_client.slack_client")
def test_connectivity_check_channel_not_found(mock_client):
    mock_client.auth_test.return_value = {"user": "portal-for-slack"}
    mock_client.conversations_info.side_effect = SlackApiError(
        "boom", {"error": "channel_not_found"}
    )

    result = run_connectivity_check("C_BAD")

    assert result.ok is False
    assert result.auth_ok is True
    assert result.channel_ok is False
    assert "не нашёл" in result.channel_message.lower()


@patch("core.slack_client.slack_client")
def test_connectivity_check_bot_not_invited(mock_client):
    mock_client.auth_test.return_value = {"user": "portal-for-slack"}
    mock_client.conversations_info.return_value = {
        "channel": {"name": "team-internal", "is_member": False}
    }

    result = run_connectivity_check("C123")

    assert result.ok is False
    assert result.channel_ok is False
    assert "/invite" in result.channel_message


@patch("core.slack_client.slack_client")
def test_connectivity_check_timeout_no_traceback_leak(mock_client):
    mock_client.auth_test.side_effect = TimeoutError("connection timed out")

    result = run_connectivity_check("C123")

    assert result.ok is False
    assert result.auth_ok is False
    # A human-readable message, not a raw traceback/exception repr.
    assert "TimeoutError" not in result.auth_message
    assert "Traceback" not in result.auth_message
    assert "не ответил" in result.auth_message


def test_connectivity_check_empty_channel_id():
    with patch("core.slack_client.slack_client") as mock_client:
        mock_client.auth_test.return_value = {"user": "portal-for-slack"}
        result = run_connectivity_check("")

    assert result.channel_ok is False
    assert "Введите ID канала команды" in result.channel_message
