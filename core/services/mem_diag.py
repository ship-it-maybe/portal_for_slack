"""Optional diagnostics for process memory use."""

from __future__ import annotations

import logging
import os
import threading
import tracemalloc

logger = logging.getLogger("support_comms.memdiag")

_ENABLED_VALUES = {"1", "true", "yes", "on"}


def _rss_mb() -> int:
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return -1


def start_tracemalloc_watcher_if_enabled() -> threading.Thread | None:
    if os.getenv("WORKER_TRACEMALLOC", "").strip().lower() not in _ENABLED_VALUES:
        return None

    interval = max(30, int(os.getenv("WORKER_TRACEMALLOC_INTERVAL_SEC", "300")))
    top_n = max(1, int(os.getenv("WORKER_TRACEMALLOC_TOP", "10")))
    frames = max(1, int(os.getenv("WORKER_TRACEMALLOC_FRAMES", "10")))

    tracemalloc.start(frames)

    def _loop() -> None:
        stop = threading.Event()
        baseline: tracemalloc.Snapshot | None = None
        while not stop.wait(interval):
            try:
                snap = tracemalloc.take_snapshot()
                rss = _rss_mb()
                if baseline is None:
                    baseline = snap
                    logger.info("tracemalloc: baseline set (RSS=%d MiB)", rss)
                    continue
                stats = snap.compare_to(baseline, "lineno")[:top_n]
                logger.info(
                    "tracemalloc: RSS=%d MiB, top %d growth since baseline:", rss, top_n
                )
                for stat in stats:
                    logger.info("tracemalloc:   %s", stat)
            except Exception as exc:  # noqa: BLE001
                logger.warning("tracemalloc watcher error: %s", exc)

    thread = threading.Thread(target=_loop, name="tracemalloc-watcher", daemon=True)
    thread.start()
    logger.info(
        "tracemalloc watcher started (interval=%ds, top=%d, frames=%d)",
        interval,
        top_n,
        frames,
    )
    return thread
