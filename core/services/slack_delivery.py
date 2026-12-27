"""Correlate an uncertain Slack write with a single message by this bot."""

from __future__ import annotations

import re
from copy import copy
from datetime import datetime
from typing import Any

from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient


SLACK_TS = re.compile(r"\d+\.\d{1,6}")


def confirmed_message_ts(response: Any, channel: str) -> str | None:
    """Only bind a Slack receipt to the destination that was requested."""
    if not response or response.get("ok", True) is not True or response.get("channel", channel) != channel:
        return None
    ts = response.get("ts")
    return ts if isinstance(ts, str) and SLACK_TS.fullmatch(ts) else None


def single_attempt(client: WebClient) -> WebClient:
    # The SDK's transport retry may repeat a side effect after a lost response.
    # A request-scoped copy keeps reads and other workers' retry settings intact.
    if isinstance(client, WebClient) and client.retry_handlers:
        client = copy(client)
        client.retry_handlers = []
    return client


def definite_rejection(exc: SlackApiError) -> bool:
    response = exc.response
    return bool(
        response and getattr(response, "status_code", 200) < 500
        and response.get("error") and response.get("error") not in (
            "internal_error", "fatal_error", "request_timeout", "service_unavailable",
        )
    )


def find_sent_message(
    client: WebClient, channel: str, expected: dict, *, thread_ts: str = "", since: datetime,
) -> str:
    identity = client.auth_test()
    bot_id, user_id = identity.get("bot_id"), identity.get("user_id")
    if identity.get("ok", True) is not True or (not bot_id and not user_id):
        raise ValueError("bot identity unavailable")
    matches: set[str] = set()
    params: dict[str, Any] = {"channel": channel, "limit": 100, "include_all_metadata": True}
    for _page in range(20):
        if thread_ts:
            response = client.conversations_replies(ts=thread_ts, **params)
        else:
            response = client.conversations_history(oldest=str(since.timestamp() - 30), **params)
        if response.get("ok", True) is not True or not isinstance(response.get("messages"), list):
            raise ValueError("message search unavailable")
        messages: list[dict] = response["messages"]
        for message in messages:
            ts = message.get("ts") or ""
            if not SLACK_TS.fullmatch(ts) or message.get("metadata") != expected:
                continue
            if bot_id:
                if message.get("bot_id") != bot_id:
                    continue
            elif message.get("user") != user_id or not message.get("bot_id"):
                continue
            root = message.get("thread_ts") or ""
            if (thread_ts and root == thread_ts and ts != root) or (not thread_ts and root in ("", ts)):
                matches.add(ts)
        cursor = (response.get("response_metadata") or {}).get("next_cursor", "")
        if not response.get("has_more") and not cursor:
            break
        if not cursor:
            raise ValueError("message search incomplete")
        params["cursor"] = cursor
    else:
        raise ValueError("message search page limit reached")
    if len(matches) != 1:
        raise ValueError("message not found or ambiguous")
    return matches.pop()
