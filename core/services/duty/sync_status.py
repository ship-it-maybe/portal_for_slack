"""Shared, expiring evidence of roster reads; never store upstream payloads.

Production uses the configured Redis cache shared by web and Celery. A cache
outage/expiry means unknown, never a synthetic successful synchronization.
Configuration changes naturally start a new history. Probe receipts are separate
from receipts for applied schedules, including their last complete read.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import wraps
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from core.db_resilience import retriable_db
from core.models import Team
from core.services.duty.changes import roster_snapshot, roster_changes

logger = logging.getLogger("support_comms.duty.sync_status")
STATUS_TTL = 7 * 24 * 60 * 60


class _SyncReport(Protocol):
    outcome: str
    matched: int | None
    denied: bool
    created: int
    updated: int
    deleted: int
    members_created: int
    errors: list[str]
    changes: list[dict[str, str]]


_Report = TypeVar("_Report", bound=_SyncReport)


@dataclass(frozen=True)
class SyncStatus:
    outcome: str = "unknown"
    attempted_at: datetime | None = None
    last_complete_at: datetime | None = None
    check_only: bool = False
    matched: int | None = None
    denied: bool = False
    unchanged: bool = False

    @property
    def label(self) -> str:
        if self.outcome == "failed" and self.denied:
            return _("Google denied access. Check sharing settings for the account connected to the bot.")
        if self.outcome == "success":
            if self.matched == 0:
                return _("No matching shifts in the source.")
            if self.check_only:
                return _("Read complete. No shifts were saved.")
            if self.unchanged:
                return _("No changes to the schedule. Manual assignments are kept.")
        if self.check_only and self.outcome == "partial":
            return _("Incomplete source read. No shifts were saved.")
        return {
            "unknown": _("No data about the last synchronization."),
            "not_configured": _("Source is not configured."),
            "credentials_missing": _("Google connection is not configured. Ask the installation administrator."),
            "success": _("Complete source read."),
            "partial": _(
                "Incomplete source read. No shifts were saved. Existing assignments were preserved."
            ),
            "failed": _(
                "Source could not be read. Check Google access and connection settings; existing shifts were preserved."
            ),
        }.get(self.outcome, _("No data about the last synchronization."))


def access_denied(error: Exception) -> bool:
    """Google API and published CSV use different HTTP clients."""
    status = getattr(getattr(error, "resp", None), "status", None)
    code = getattr(getattr(error, "response", None), "status_code", None)
    return status in (401, 403) or code in (401, 403)


def _key(team: Team, source: str, check_only: bool) -> str:
    if source not in {"gcal", "sheet"}:
        raise ValueError("Unknown roster source")
    source_config: Any = team.duty_sheet_url if source == "sheet" else list(
        team.duty_calendars.filter(is_active=True).order_by("pk")
        .values_list("calendar_id", "is_default")
    )
    # Hash credentials as well: replacing an account must not inherit another
    # account's successful read. No credential or source address enters Redis.
    config = [team.pk, team.duty_tz, source_config,
              [os.getenv(name, "") for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN")],
              str(settings.DATABASES["default"].get("NAME", ""))]
    digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    return f"duty:sync:v1:{source}:{int(check_only)}:{digest}"


def sync_status(team: Team, source: str, *, check_only: bool = False) -> SyncStatus:
    try:
        value = cache.get(_key(team, source, check_only))
        return SyncStatus(**value) if value else SyncStatus(check_only=check_only)
    except Exception as exc:  # noqa: BLE001 — status evidence must not break the roster
        logger.warning(
            "Roster status unavailable operation=read team_id=%s source=%s check_only=%s error=%s",
            team.pk, source, check_only, type(exc).__name__,
        )
        return SyncStatus(check_only=check_only)


def record_sync(source: str) -> Callable[[Callable[..., _Report]], Callable[..., _Report]]:
    """Record every entry point, including scheduled runs and failed attempts."""
    def decorate(function: Callable[..., _Report]) -> Callable[..., _Report]:
        @wraps(function)
        @retriable_db(label="duty.sync")
        def run(team: Team, *args: Any, check_only: bool = False, **kwargs: Any) -> _Report:
            attempted_at = timezone.now()
            key = _key(team, source, check_only)
            previous = sync_status(team, source, check_only=check_only)
            outcome = "failed"
            matched = None
            denied = unchanged = False
            try:
                with transaction.atomic():
                    Team.objects.select_for_update().get(pk=team.pk)
                    before = roster_snapshot(team)
                    report = function(team, *args, **kwargs)
                    if not report.errors:
                        report.changes = roster_changes(before, roster_snapshot(team))
                    if check_only or report.errors:
                        transaction.set_rollback(True)
                        report.created = report.updated = report.deleted = report.members_created = 0
                outcome = report.outcome
                matched, denied = report.matched, report.denied
                unchanged = not check_only and not (report.created or report.updated or report.deleted)
                return report
            finally:
                receipt = SyncStatus(
                    outcome=outcome, attempted_at=attempted_at,
                    last_complete_at=timezone.now() if outcome == "success" else previous.last_complete_at,
                    check_only=check_only, matched=matched, denied=denied, unchanged=unchanged,
                )
                try:
                    cache.set(key, asdict(receipt), timeout=STATUS_TTL)
                except Exception as exc:  # noqa: BLE001 — reporting must not change a completed sync
                    logger.warning(
                        "Roster status unavailable operation=write team_id=%s source=%s check_only=%s error=%s",
                        team.pk, source, check_only, type(exc).__name__,
                    )
        return run
    return decorate
