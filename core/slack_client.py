"""Share one Slack Web API client within each process."""

from __future__ import annotations

import os

from slack_sdk import WebClient


def build_slack_client() -> WebClient:
    return WebClient(
        token=os.getenv("SLACK_OAUTH_TOKEN"),
        user_agent_suffix=os.getenv("SLACK_APP_NAME", "unknown"),
    )


slack_client: WebClient = build_slack_client()
