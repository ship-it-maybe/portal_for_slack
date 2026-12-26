"""Check the running Celery configuration, including broker and schedule settings."""

from core import celery_app
from core.celery import application
from core.services.mirror_pipeline import MIRROR_DELIVER_RETRY_DELAYS_SEC


def test_core_package_bootstraps_the_project_celery_app():
    """Any Django process that imports the `core` package must get the same
    Celery app as worker/beat; otherwise shared_task.apply_async goes to the default app."""
    assert celery_app is application


def test_acks_late_and_prefetch_are_actually_applied():
    """Idempotency invariant: at-most-once task delivery to a single worker."""
    conf = application.conf
    assert conf.task_acks_late is True
    assert conf.worker_prefetch_multiplier == 1


def test_broker_retry_on_startup_applied():
    """Must not be an inert setting."""
    assert application.conf.broker_connection_retry_on_startup is True


def test_visibility_timeout_set_and_exceeds_mirror_retry_envelope():
    """visibility_timeout is set and comfortably exceeds the maximum
    mirror-retry countdown, otherwise a second worker would pick up the
    deferred retry before the countdown expires (a duplicate under acks_late)."""
    options = application.conf.broker_transport_options or {}
    visibility_timeout = options.get("visibility_timeout")
    assert visibility_timeout is not None
    assert visibility_timeout > max(MIRROR_DELIVER_RETRY_DELAYS_SEC)


def test_broker_socket_timeouts_applied():
    """Without socket_timeout, recv() on a half-open socket to Redis hangs
    forever; in a gevent worker that gets stuck inside the failure callback
    (acks_late ack / task-failed event) → a zombie greenlet burns a pool
    slot and pins an ExceptionInfo. The timeout must be noticeably larger
    than kombu's BRPOP timeout (~2s), so it doesn't interfere with normal
    blocking operations."""
    options = application.conf.broker_transport_options or {}
    assert options.get("socket_timeout") == 30
    assert options.get("socket_connect_timeout") == 10
    assert options.get("socket_keepalive") is True
    assert options.get("retry_on_timeout") is True
    assert options["socket_timeout"] > 2  # ≫ kombu's BRPOP timeout


def test_beat_schedule_entries_have_expires():
    """Every periodic task has `expires` set (less than the interval), so
    ticks stacked up during worker downtime don't all fire at once on
    recovery (thundering herd) — expired ones are quietly dropped by Celery,
    which is safe thanks to the tasks' claim-then-act idempotency."""
    schedule = application.conf.beat_schedule
    assert schedule, "Expected at least one scheduled task."
    for name, entry in schedule.items():
        expires = (entry.get("options") or {}).get("expires")
        assert expires is not None, f"{name} needs options.expires"
        assert expires > 0, f"{name} needs a positive expiry"


def test_sla_tick_runs_every_ten_minutes():
    """SLA is measured in hours, minute-level precision is excessive — the
    sla_tick frequency was lowered from */1 to */10 (idle consumption;
    profiling showed 1440 runs/day, 76% of the celery-worker's task volume)."""
    entry = application.conf.beat_schedule["sla_tick"]
    assert entry["schedule"]._orig_minute == "*/10"
    assert entry["options"]["expires"] == 9 * 60  # slightly less than the interval


def test_beat_max_loop_interval_and_redbeat_lock_timeout_coordinated():
    """RedBeat by default wakes the scheduler on every nearest due tick
    (effectively ~once a minute with the old sla_tick=*/1) — a constant
    "floor" of CPU/Redis polling, independent of actual load. The schedule
    is static, so we raise the loop ceiling. lock_timeout must keep a
    noticeable (5x) margin over the loop, otherwise beat can lose leadership
    between ticks (celery-redbeat 2.3.3: RedBeatScheduler.tick() extends the
    lock every cycle, but if a cycle runs longer than lock_timeout, the lock
    expires before it's extended)."""
    conf = application.conf
    assert conf.beat_max_loop_interval == 60
    assert conf.redbeat_lock_timeout == 60 * 5
    assert conf.redbeat_lock_timeout > conf.beat_max_loop_interval * 3


def test_sla_tick_batch_scales_with_schedule_interval():
    """Process at least 200 overdue requests per scheduled minute."""
    from core.tasks import SLA_TICK_BATCH

    entry = application.conf.beat_schedule["sla_tick"]
    interval_minutes = int(entry["schedule"]._orig_minute.removeprefix("*/"))
    assert SLA_TICK_BATCH >= 200 * interval_minutes, (
        f"A batch of {SLA_TICK_BATCH} cannot keep up with a {interval_minutes}-minute interval."
    )
