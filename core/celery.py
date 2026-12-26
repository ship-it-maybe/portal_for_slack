import logging
import os
from pathlib import Path

from celery import Celery
from celery.schedules import crontab
from celery.signals import worker_ready
from dotenv import load_dotenv

from core.settings.redis_url import with_redis_password

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")

# Celery reads the environment before Django's settings when selecting the broker URL.
for _redis_var in ("CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"):
    _redis_val = os.environ.get(_redis_var)
    if _redis_val:
        os.environ[_redis_var] = with_redis_password(_redis_val)

application = Celery("portal-for-slack")

application.config_from_object("django.conf:settings", namespace="CELERY")
application.conf.redbeat_redis_url = application.conf.broker_url

application.autodiscover_tasks()

# Keep the scheduler lock alive between RedBeat ticks.
application.conf.beat_max_loop_interval = 60
application.conf.redbeat_lock_timeout = 60 * 5

# Retries for the Slack WebClient also apply to celery processes (worker/beat post to Slack too).
try:
    from core.slack_client import slack_client

    from core.slack_retry import configure_slack_retries

    configure_slack_retries(slack_client)
except Exception as exc:  # noqa: BLE001
    logging.getLogger("support_comms.celery").warning(
        "could not attach Slack retry handlers on celery startup: %s", exc
    )


# `expires` is set a bit under the schedule interval: when a worker recovers
# after downtime (outage/deploy), stale ticks accumulated by RedBeat during
# the gap don't all fire at once (thundering herd) — Celery silently drops
# them as expired instead. claim-then-act makes skipping a tick safe (the
# next scheduled tick catches up on the work).
application.conf.beat_schedule = {
    "sla_tick": {
        "task": "core.tasks.sla_tick",
        "schedule": crontab(minute="*/10"),
        "options": {"expires": 9 * 60},
    },
    "auto_close_tick": {
        "task": "core.tasks.auto_close_tick",
        "schedule": crontab(minute="*/15"),
        "options": {"expires": 14 * 60},
    },
    # Worker liveness. The task is executed by the worker ITSELF, so a fresh
    # file proves it's draining the queue (a stronger signal than `celery
    # inspect ping`). Cost is one os.utime call per minute, versus ~1.2s CPU
    # for the previous exec-based probe (see core/services/heartbeat.py).
    "heartbeat_tick": {
        "task": "core.tasks.heartbeat_tick",
        "schedule": crontab(minute="*/1"),
        "options": {"expires": 55},
    },
    "retention_tick": {
        "task": "core.tasks.retention_tick",
        "schedule": crontab(minute=0, hour=3),
        "options": {"expires": 23 * 3600},
    },
    "cleanup_processed_events": {
        "task": "core.tasks.cleanup_processed_events",
        "schedule": crontab(minute=0, hour=4),
        "options": {"expires": 23 * 3600},
    },
    "reclaim_mirror_reservations": {
        "task": "core.tasks.reclaim_mirror_reservations_tick",
        "schedule": crontab(minute="*/5"),
        "options": {"expires": 4 * 60},
    },
    "refresh_resolution_cards": {
        "task": "core.tasks.refresh_resolution_cards_tick",
        "schedule": crontab(minute="*/5"),
        "options": {"expires": 4 * 60},
    },
    "ops_health_tick": {
        "task": "core.tasks.ops_health_tick",
        "schedule": crontab(minute=5),
        "options": {"expires": 55 * 60},
    },
    "ops_weekly_digest": {
        "task": "core.tasks.ops_weekly_digest_tick",
        "schedule": crontab(minute=0, hour=7, day_of_week="mon"),
        "options": {"expires": 6 * 24 * 3600},
    },
    # Once an hour — sync the duty roster from Google Calendar (per-team,
    # best-effort, source=gcal only, see core/services/duty/gcal_sync.py).
    "gcal_roster_sync": {
        "task": "core.tasks.gcal_roster_sync_tick",
        "schedule": crontab(minute=10),
        "options": {"expires": 55 * 60},
    },
    # Once an hour — sync the duty roster from a published Google Sheets CSV
    # (per-team, best-effort, source=sheet only, see
    # core/services/duty/sheet_sync.py). Runs at a different minute from
    # gcal_roster_sync (:10) so they don't collide on the same beat tick.
    "sheet_roster_sync": {
        "task": "core.tasks.sheet_roster_sync_tick",
        "schedule": crontab(minute=15),
        "options": {"expires": 55 * 60},
    },
}


@worker_ready.connect
def _touch_heartbeat_on_start(**_kwargs: object) -> None:
    # First heartbeat right at worker startup. Without it, the file wouldn't
    # appear until the first `heartbeat_tick` (up to a minute later), and the
    # liveness probe would kill the pod on a cold start.
    from django.conf import settings

    from core.services.heartbeat import touch

    touch(settings.HEARTBEAT_WORKER_FILE)


@worker_ready.connect
def _start_mem_diag(**_kwargs: object) -> None:
    from core.services.mem_diag import start_tracemalloc_watcher_if_enabled

    start_tracemalloc_watcher_if_enabled()
