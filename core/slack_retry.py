"""Configure retry handling on the Slack Web API client."""

from __future__ import annotations

import logging

from slack_sdk.http_retry.builtin_handlers import (
    ConnectionErrorRetryHandler,
    RateLimitErrorRetryHandler,
    ServerErrorRetryHandler,
)

logger = logging.getLogger("support_comms.slack_retry")

_MAX_RETRY = 3


def configure_slack_retries(client: object) -> None:
    handlers = getattr(client, "retry_handlers", None)
    if handlers is None:
        logger.warning("slack client has no retry_handlers attribute — skip")
        return

    existing = {type(h) for h in handlers}
    for cls in (
        ConnectionErrorRetryHandler,
        ServerErrorRetryHandler,
        RateLimitErrorRetryHandler,
    ):
        if cls not in existing:
            handlers.append(cls(max_retry_count=_MAX_RETRY))
