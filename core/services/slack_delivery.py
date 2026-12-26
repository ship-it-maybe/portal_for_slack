"""Correlate an uncertain Slack write with a single message by this bot."""

from __future__ import annotations

import re
from copy import copy
from datetime import datetime
from typing import Any

from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient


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
    if not bot_id and not user_id:
        raise ValueError("bot identity unavailable")
    matches: set[str] = set()
    params: dict[str, Any] = {"channel": channel, "limit": 100, "include_all_metadata": True}
    for _page in range(20):
        if thread_ts:
            response = client.conversations_replies(ts=thread_ts, **params)
        else:
            response = client.conversations_history(oldest=str(since.timestamp() - 30), **params)
        messages: list[dict] = response.get("messages") or []
        for message in messages:
            ts = message.get("ts") or ""
            if not re.fullmatch(r"\d+\.\d{1,6}", ts) or message.get("metadata") != expected:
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
