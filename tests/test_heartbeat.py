"""Liveness via a heartbeat file instead of exec probes that boot Django.

A week of staging profiling showed: celery-scheduler 1.01 and celery-worker
0.92 core-hours/day — 79% of the whole stack's consumption while doing
essentially no useful work. The cause wasn't the tasks: both probes were
`exec ["make", ...]` every 30s (2880 runs/day), and each run is `make` ->
`poetry run python` -> a full Django import + DB/Redis connect. For
comparison, bolt with an HTTP probe costs 0.0010 cores — 42x less than the
"idle" scheduler.
"""

from __future__ import annotations

import time
from pathlib import Path


from core.services import heartbeat


def test_touch_creates_file_with_current_mtime(tmp_path):
    p = tmp_path / "alive"
    heartbeat.touch(p)
    assert p.exists()
    assert time.time() - p.stat().st_mtime < 5


def test_touch_refreshes_existing_file(tmp_path):
    p = tmp_path / "alive"
    p.write_text("", encoding="utf-8")
    import os

    old = time.time() - 600
    os.utime(p, (old, old))

    heartbeat.touch(p)
    assert time.time() - p.stat().st_mtime < 5, "The heartbeat timestamp should advance."


def test_touch_creates_parent_dirs(tmp_path):
    p = tmp_path / "nested" / "dir" / "alive"
    heartbeat.touch(p)
    assert p.exists()


def test_touch_never_raises_on_bad_path():
    """Liveness must not crash the worker: a write failure gets logged, not raised."""
    heartbeat.touch(Path("/proc/definitely/not/writable/alive"))


def test_heartbeat_tick_task_touches_worker_file(tmp_path, settings):
    """The task runs ON THE WORKER — its success proves the worker is alive and
    actually draining the queue (stronger evidence than `celery inspect ping`)."""
    from core.tasks import heartbeat_tick

    target = tmp_path / "worker-alive"
    settings.HEARTBEAT_WORKER_FILE = str(target)

    heartbeat_tick()

    assert target.exists()
    assert time.time() - target.stat().st_mtime < 5
