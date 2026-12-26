"""Expose a local scheduler heartbeat without depending on the queue."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from redbeat import RedBeatScheduler

from core.services.heartbeat import touch


class HeartbeatRedBeatScheduler(RedBeatScheduler):
    """Update the heartbeat on each RedBeat tick."""

    def tick(self, *args: Any, **kwargs: Any) -> Any:  # type: ignore[override]
        touch(settings.HEARTBEAT_BEAT_FILE)
        return super().tick(*args, **kwargs)
