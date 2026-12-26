"""Liveness and readiness checks for the web and Socket Mode processes."""

from __future__ import annotations

import http
import logging
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from django.core.cache import cache
from django.db import connection
from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_safe

from core.db_resilience import retry_on_db_blip

logger = logging.getLogger("support_comms.health")


def check_db() -> bool:
    try:
        for attempt in retry_on_db_blip(attempts=2, base_delay=0, label="check_db"):
            with attempt:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT 1")
                    cursor.fetchone()
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("readiness: DB check failed (2 tries): %s", exc)
        return False


def check_redis() -> bool:
    try:
        cache.set("healthz:ping", "1", 5)
        return cache.get("healthz:ping") == "1"
    except Exception as exc:  # noqa: BLE001
        logger.warning("readiness: Redis check failed: %s", exc)
        return False


def redis_auth_error() -> Exception | None:
    import redis

    try:
        cache.set("healthz:ping:auth", "1", 5)
    except redis.exceptions.AuthenticationError as exc:
        return exc
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        if "NOAUTH" in text or "WRONGPASS" in text:
            return exc
        return None
    return None


@require_safe
def readyz_view(_request: HttpRequest) -> HttpResponse:
    # Avoid opening a database connection on every readiness probe.
    ok = check_redis()
    return HttpResponse(status=http.HTTPStatus.NO_CONTENT if ok else http.HTTPStatus.SERVICE_UNAVAILABLE)


@require_safe
def healthz_view(_request: HttpRequest) -> HttpResponse:
    return HttpResponse(status=http.HTTPStatus.NO_CONTENT)


def bolt_readiness(ws_alive: bool) -> bool:
    """Check Socket Mode and Redis without opening a database connection."""
    return ws_alive and check_redis()


def _make_handler(
    liveness: Callable[[], bool], readiness: Callable[[], bool]
) -> type[BaseHTTPRequestHandler]:
    class _HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0].rstrip("/")
            if path.endswith("readyz"):
                ok = readiness()
            elif path.endswith("healthz"):
                ok = liveness()
            else:
                ok = True
            status = (
                http.HTTPStatus.NO_CONTENT if ok else http.HTTPStatus.SERVICE_UNAVAILABLE
            )
            self.send_response(status)
            self.end_headers()

        def log_message(self, *_args: object) -> None:  # noqa: N802
            return

    return _HealthHandler


def run_health_server(
    liveness: Callable[[], bool],
    readiness: Callable[[], bool],
    port: int = 7070,
) -> ThreadingHTTPServer:
    """Serve health checks independently of the Socket Mode event loop."""
    server = ThreadingHTTPServer(("0.0.0.0", port), _make_handler(liveness, readiness))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server
