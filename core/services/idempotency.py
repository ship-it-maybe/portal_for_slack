"""Deduplicate Slack retries and guard concurrent state changes."""

from __future__ import annotations

from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import QuerySet


def make_event_key(channel_id: str, ts: str, kind: str = "msg") -> str:
    return f"{kind}:{channel_id}:{ts}"


def mark_processed(event_key: str) -> bool:
    """Return true only for the caller that claimed the event."""
    from core.models import ProcessedEvent

    try:
        with transaction.atomic():
            ProcessedEvent.objects.create(event_key=event_key)
        return True
    except IntegrityError:
        return False


claim_key = mark_processed


def conditional_update(queryset: QuerySet, **fields: Any) -> int:
    """Update the row only if it still matches the expected state."""
    return queryset.update(**fields)
