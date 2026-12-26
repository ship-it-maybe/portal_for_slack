"""Check the dependencies and background processes used by Portal."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from core.health import check_db, check_redis


class Command(BaseCommand):
    help = "Check PostgreSQL and Redis. Exits with 1 on failure."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--liveness",
            action="store_true",
            help=(
                "Only check the Redis broker. "
                "Use for a scheduler probe when a database outage "
                "should leave the scheduler running. "
                "The default check includes the database."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        liveness = bool(options.get("liveness"))
        redis_ok = check_redis()
        db_ok = True if liveness else check_db()
        if db_ok and redis_ok:
            self.stdout.write("health: ok" + (" (redis)" if liveness else " (db, redis)"))
            return
        self.stderr.write(f"health: FAIL db={db_ok} redis={redis_ok}")
        raise SystemExit(1)
