import json as _json
import logging as _logging
import os as _os
import re as _re

from core import slack_diagnostics as _diagnostics

LOG_TYPE = _os.getenv("LOG_TYPE", "text")
LOG_LEVEL = _os.getenv("LOG_LEVEL", "INFO")

_TEXT_FORMAT = "%(asctime)s %(levelname)-8s %(name)s [%(process)d] %(message)s"
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"


class JsonFormatter(_logging.Formatter):
    """Emit one JSON object per log record."""

    def format(self, record: _logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": self.formatTime(record, _TIME_FORMAT),
            "level": record.levelname,
            "logger": record.name,
            "process": record.process,
            "message": record.getMessage(),
            "runtime_id": _diagnostics.RUNTIME_ID,
            "pod": _diagnostics.POD_NAME,
        }
        context = _diagnostics.log_context(record)
        if context:
            payload["slack"] = context
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack"] = self.formatStack(record.stack_info)
        return _json.dumps(payload, ensure_ascii=False, default=str)


class TextFormatter(_logging.Formatter):
    def __init__(self) -> None:
        super().__init__(_TEXT_FORMAT, _TIME_FORMAT)

    def format(self, record: _logging.LogRecord) -> str:
        result = super().format(record)
        result += f" runtime_id={_diagnostics.RUNTIME_ID} pod={_diagnostics.POD_NAME}"
        context = _diagnostics.log_context(record)
        if context:
            result += " slack=" + _json.dumps(context, ensure_ascii=False)
        return result


class SlackLibraryNoiseFilter(_logging.Filter):

    _PREFIXES = ("slack_bolt", "slack_sdk")
    # Exact SDK 3.35 lifecycle messages only. Other INFO/DEBUG messages may
    # contain payloads, tokens or the authenticated WebSocket URL.
    _LIFECYCLE = _re.compile(
        r"(?:Connecting to a new endpoint\.\.\.|Connected to a new endpoint\.\.\."
        r"|(?:A new session has been established|The connection has been closed"
        r"|Received CLOSE event\. Reconnecting\.\.\."
        r"|Starting to receive messages from a new connection"
        r"|Stopped receiving messages from a connection"
        r"|The session seems to be already closed\. Reconnecting\.\.\.)"
        r" \(session id: (?:[0-9a-f-]{36}|None)\)"
        r"|The connection seems to be stale\. Disconnecting\.\.\."
        r" \(session id: [0-9a-f-]{36}, reason: disconnected for [0-9.]+\+ seconds\))\Z"
    )

    def filter(self, record: _logging.LogRecord) -> bool:
        if record.levelno >= _logging.WARNING:
            return True
        if record.levelno == _logging.INFO and record.name.startswith(self._PREFIXES):
            return bool(self._LIFECYCLE.fullmatch(record.getMessage()))
        return not record.name.startswith(self._PREFIXES)


LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "text": {"()": "core.settings.logging.TextFormatter"},
        "json": {"()": "core.settings.logging.JsonFormatter"},
    },
    "filters": {
        "slack_library_noise": {"()": "core.settings.logging.SlackLibraryNoiseFilter"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json" if LOG_TYPE == "json" else "text",
            "filters": ["slack_library_noise"],
        }
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        "support_comms": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "slack_bolt": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "slack_sdk": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
