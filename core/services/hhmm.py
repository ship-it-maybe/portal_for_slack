"""Parse local clock settings shared by forms and deadline calculations."""

from __future__ import annotations

from datetime import time

from django.utils.translation import gettext as translate


def parse_hhmm(value: object) -> time:
    if isinstance(value, time):
        return value
    raw = str(value).strip()
    parts = raw.split(":")
    if len(parts) != 2:
        raise ValueError(translate("Enter a time in HH:MM format."))
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise ValueError(translate("Enter a time in HH:MM format.")) from exc
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(translate("Enter a time in HH:MM format."))
    return time(h, m)


def normalize_hhmm(value: str) -> str:
    t = parse_hhmm(value)
    return f"{t.hour:02d}:{t.minute:02d}"
