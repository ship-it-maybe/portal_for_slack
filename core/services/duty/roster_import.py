"""CSV import for the duty roster admin flow."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import IO

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils.text import slugify
from django.utils.translation import gettext as translate

from core.models import DutyMember, DutyRosterEntry, Team

CSV_IMPORT_COLUMNS: tuple[str, str, str, str] = ("date", "role", "slack_user_id", "display_name")


@dataclass
class RosterImportRowError:
    line: int
    message: str


@dataclass
class RosterImportReport:
    dry_run: bool = False
    created: int = 0
    updated: int = 0
    errors: list[RosterImportRowError] = field(default_factory=list)


class _DryRunRollback(Exception):
    """Internal signal to roll back a dry-run transaction quietly."""


def _parse_date(raw: str | None) -> date:
    raw = (raw or "").strip()
    if not raw:
        raise ValueError(translate("Enter a date."))
    try:
        return date.fromisoformat(raw)
    except ValueError:
        try:
            return datetime.strptime(raw, "%d.%m.%Y").date()
        except ValueError as exc:
            raise ValueError(
                translate("Use YYYY-MM-DD or DD.MM.YYYY for dates.")
            ) from exc


def _normalize_role(raw: str | None) -> str:
    slug = slugify((raw or "").strip(), allow_unicode=False)
    return (slug or "default")[:32]


def _resolve_member(team: Team, row: dict) -> DutyMember:
    _, _, uid_col, display_col = CSV_IMPORT_COLUMNS
    slack_user_id = (row.get(uid_col) or "").strip()
    display_name = (row.get(display_col) or "").strip()
    if slack_user_id:
        member = DutyMember.objects.filter(team=team, slack_user_id=slack_user_id).first()
        if member is None:
            raise ValueError(
                translate("No duty officer matches this Slack member ID.")
            )
        return member
    if display_name:
        matches = list(DutyMember.objects.filter(team=team, display_name=display_name))
        if not matches:
            raise ValueError(
                translate("No duty officer matches this name.")
            )
        if len(matches) > 1:
            raise ValueError(
                translate("Several duty officers have this name. Use slack_user_id.")
            )
        return matches[0]
    raise ValueError(translate("Enter slack_user_id or display_name."))


def _format_error(exc: Exception) -> str:
    if isinstance(exc, DjangoValidationError):
        return "; ".join(exc.messages)
    return str(exc)


def _apply_row(team: Team, row: dict) -> tuple[DutyRosterEntry, bool]:
    """Create or update a single roster row. Returns (entry, created)."""
    date_col, role_col, _, _ = CSV_IMPORT_COLUMNS
    date_val = _parse_date(row.get(date_col))
    role = _normalize_role(row.get(role_col))
    member = _resolve_member(team, row)

    existing = DutyRosterEntry.objects.filter(team=team, date=date_val, role=role).first()
    if existing is not None:
        existing.member = member
        existing.full_clean()
        existing.save(update_fields=["member"])
        return existing, False

    entry = DutyRosterEntry(team=team, date=date_val, role=role, member=member)
    entry.full_clean()
    entry.save()
    return entry, True


def _read_rows(fileobj: IO[bytes] | IO[str]) -> list[tuple[int, dict]]:
    raw = fileobj.read()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(raw))
    return list(enumerate(reader, start=2))


def import_roster_csv(
    team: Team, fileobj: IO[bytes] | IO[str], dry_run: bool = True
) -> RosterImportReport:
    report = RosterImportReport(dry_run=dry_run)
    rows = _read_rows(fileobj)

    try:
        with transaction.atomic():
            for line_no, row in rows:
                try:
                    _entry, created = _apply_row(team, row)
                except (ValueError, DjangoValidationError) as exc:
                    report.errors.append(RosterImportRowError(line_no, _format_error(exc)))
                    continue
                if created:
                    report.created += 1
                else:
                    report.updated += 1
            if dry_run:
                raise _DryRunRollback()
    except _DryRunRollback:
        pass

    return report
