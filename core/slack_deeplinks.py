"""Build workspace-aware Slack links."""

from __future__ import annotations

import os

WORKSPACE_DOMAIN = os.getenv("SLACK_WORKSPACE_DOMAIN", "slack.com")

TEAM_ID = os.getenv("SLACK_TEAM_ID", "")


def user_link(user_id: str) -> str:
    if TEAM_ID:
        return f"slack://user?team={TEAM_ID}&id={user_id}"
    return f"https://{WORKSPACE_DOMAIN}/team/{user_id}"
