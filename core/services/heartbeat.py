"""File-based liveness checks for Celery processes."""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger("support_comms.heartbeat")


def touch(path: str | Path) -> None:
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            os.utime(p, None)
        else:
            p.touch()
    except Exception as exc:  # noqa: BLE001
        logger.warning("heartbeat touch failed for %s: %s", path, exc)
