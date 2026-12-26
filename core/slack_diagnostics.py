"""Safe Socket Mode and listener breadcrumbs; no message text or credentials."""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import time
import traceback
from collections.abc import Callable
from contextvars import ContextVar
from functools import wraps
from typing import Any
from uuid import uuid4

logger = logging.getLogger("support_comms.slack_diagnostics")
RUNTIME_ID = uuid4().hex[:12]
POD_NAME = os.getenv("HOSTNAME", "local")
_context: ContextVar[dict[str, str]] = ContextVar("slack_log_context", default={})
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")


def safe_identifier(value: Any) -> str:
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else "-"


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def event_coordinates(body: dict) -> dict[str, str]:
    event = _object(body.get("event"))
    container = _object(body.get("container"))
    channel = _object(body.get("channel"))
    message = _object(body.get("message"))
    view = _object(body.get("view"))
    values = {
        "event_id": body.get("event_id"),
        "event_type": event.get("type") or body.get("type"),
        "subtype": event.get("subtype"),
        "channel": event.get("channel") or container.get("channel_id") or channel.get("id"),
        "event_ts": event.get("ts") or event.get("event_ts") or container.get("message_ts"),
        "thread_ts": event.get("thread_ts") or message.get("thread_ts"),
        "callback_id": view.get("callback_id"),
    }
    return {key: safe_identifier(value) for key, value in values.items() if value is not None}


def log_context(record: logging.LogRecord) -> dict[str, str]:
    return getattr(record, "slack", None) or _context.get()


def diagnosed(handler: Callable[..., Any]) -> Callable[..., Any]:
    signature = inspect.signature(handler)

    @wraps(handler)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        arguments = signature.bind(*args, **kwargs).arguments
        body = arguments.get("body") or {"event": arguments.get("event") or {}}
        token = _context.set(event_coordinates(body))
        started = time.monotonic()
        try:
            logger.info("Slack handler started handler=%s", handler.__name__)
            result = handler(*args, **kwargs)
        except Exception as exc:
            logger.error(
                "Slack handler failed handler=%s error=%s duration_ms=%.1f",
                handler.__name__, type(exc).__name__, (time.monotonic() - started) * 1000,
            )
            raise
        else:
            logger.info(
                "Slack handler finished handler=%s duration_ms=%.1f",
                handler.__name__, (time.monotonic() - started) * 1000,
            )
            return result
        finally:
            _context.reset(token)

    return wrapped


def log_dispatch_error(error: Exception, body: dict, *, unhandled: bool = False) -> None:
    # SlackApiError.__str__ includes the response body; traceback frames suffice
    # to locate the failing call without leaking that payload or exception text.
    frames = " -> ".join(
        f"{frame.filename}:{frame.lineno} in {frame.name}"
        for frame in traceback.extract_tb(error.__traceback__)
    )
    logger.log(
        logging.WARNING if unhandled else logging.ERROR,
        "Slack dispatch %s error=%s frames=%s",
        "unhandled" if unhandled else "failed", type(error).__name__, frames,
        extra={"slack": event_coordinates(body)},
    )


def observe_socket(client: Any) -> None:
    def received(raw: str) -> None:
        try:
            envelope = json.loads(raw)
            kind = envelope.get("type")
            session = safe_identifier(client.session_id())
            if kind == "hello":
                connections = envelope.get("num_connections")
                logger.info(
                    "Slack socket hello session=%s connections=%s", session,
                    connections if isinstance(connections, int) else "unknown",
                )
            elif kind == "disconnect":
                logger.info(
                    "Slack socket disconnect requested session=%s reason=%s",
                    session, safe_identifier(envelope.get("reason")),
                )
            elif envelope.get("envelope_id"):
                coordinates = event_coordinates(envelope.get("payload") or {})
                coordinates["envelope_id"] = safe_identifier(envelope["envelope_id"])
                attempt = envelope.get("retry_attempt", 0)
                logger.info(
                    "Slack envelope received type=%s session=%s retry_attempt=%s retry_reason=%s",
                    safe_identifier(kind), session, attempt if isinstance(attempt, int) else "unknown",
                    safe_identifier(envelope.get("retry_reason")), extra={"slack": coordinates},
                )
        except Exception as exc:
            # Observability must never prevent the SDK from processing an event.
            logger.warning("Slack diagnostic metadata unavailable error=%s", type(exc).__name__)

    client.on_message_listeners.append(received)
