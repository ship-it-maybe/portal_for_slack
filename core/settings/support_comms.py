"""Prefs, exposed to code as `from django.conf import settings`."""

import os


def _bool(value: str, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


SLA_NORMAL_HOURS = _int("SLA_NORMAL_HOURS", 24)
SLA_URGENT_HOURS = _int("SLA_URGENT_HOURS", 4)
AUTO_CLOSE_HOURS = _int("AUTO_CLOSE_HOURS", 48)
AUTO_CLOSE_CLARIFY_HOURS = _int("AUTO_CLOSE_CLARIFY_HOURS", 24)
RETENTION_DAYS = _int("RETENTION_DAYS", 90)
RATE_LIMIT_PER_USER_PER_MIN = _int("RATE_LIMIT_PER_USER_PER_MIN", 10)
GCAL_TIMEOUT_SEC = _int("GCAL_TIMEOUT_SEC", 5)

# Per-container heartbeats let probes check liveness without starting Django.
HEARTBEAT_WORKER_FILE = os.getenv("HEARTBEAT_WORKER_FILE", "/tmp/scb-worker-alive")
HEARTBEAT_BEAT_FILE = os.getenv("HEARTBEAT_BEAT_FILE", "/tmp/scb-beat-alive")

WORK_DAY_START = os.getenv("WORK_DAY_START", "10:00")
WORK_DAY_END = os.getenv("WORK_DAY_END", "19:00")
SKIP_WEEKENDS = _bool(os.getenv("SKIP_WEEKENDS", "true"), True)

TRIGGER_PREFIX = os.getenv("TRIGGER_PREFIX", "!")

SLACK_DEPARTMENT_FIELD_ID = os.getenv("SLACK_DEPARTMENT_FIELD_ID", "")

# The language of Slack replies is independent of the admin interface.
BOT_LANGUAGE = os.getenv("BOT_LANGUAGE", "en")
