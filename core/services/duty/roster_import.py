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

from core.models import DutyMember, DutyRosterEntry, DutyRosterEntrySource, Team
from core.services.duty.changes import roster_snapshot, roster_changes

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
    changes: list[dict[str, str]] = field(default_factory=list)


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
    raw = (raw or "").strip()
    if not raw:
        return "default"
    slug = slugify(raw, allow_unicode=False)
    if not slug or len(slug) > 32 or any(ord(char) > 127 for char in raw):
        raise ValueError(translate("Use a role of up to 32 ASCII letters, digits, hyphens or underscores."))
    return slug


def _role_key(raw: str | None, seen: dict[str, tuple[str, str]], location: str) -> str:
    role = _normalize_role(raw)
    name = (raw or "").strip().lower() or "default"
    if role in seen and seen[role][0] != name:
        raise ValueError(translate("Role names collapse to the same key; first seen at %(location)s.") % {
            "location": seen[role][1],
        })
    seen.setdefault(role, (name, location))
    return role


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
        if not member.is_active:
            raise ValueError(translate("This duty officer is inactive."))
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
        if not matches[0].is_active:
            raise ValueError(translate("This duty officer is inactive."))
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

    existing = DutyRosterEntry.objects.select_for_update().filter(team=team, date=date_val, role=role).first()
    if existing is not None:
        if existing.source != DutyRosterEntrySource.MANUAL:
            raise ValueError(translate(
                "This shift belongs to a synchronized source. Use the schedule cell to replace it manually."
            ))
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
    reader = csv.DictReader(io.StringIO(raw), strict=True)
    headers = reader.fieldnames or []
    if (len(headers) != len(set(headers)) or set(headers) - set(CSV_IMPORT_COLUMNS)
            or not {"date", "role"} <= set(headers)
            or not {"slack_user_id", "display_name"} & set(headers)):
        raise ValueError(translate(
            "Use date, role, and slack_user_id or display_name column headings without duplicates."
        ))
    return list(enumerate(reader, start=2))


def import_roster_csv(
    team: Team, fileobj: IO[bytes] | IO[str], dry_run: bool = True
) -> RosterImportReport:
    report = RosterImportReport(dry_run=dry_run)
    try:
        rows = _read_rows(fileobj)
    except (ValueError, UnicodeError, csv.Error) as exc:
        report.errors.append(RosterImportRowError(1, str(exc)))
        return report

    try:
        with transaction.atomic():
            Team.objects.select_for_update().get(pk=team.pk)
            before = roster_snapshot(team)
            seen: dict[tuple[date, str], int] = {}
            role_names: dict[str, tuple[str, str]] = {}
            for line_no, row in rows:
                try:
                    if None in row or any(value is None for value in row.values()):
                        raise ValueError(translate("The number of cells must match the column headings."))
                    key = (_parse_date(row.get("date")), _role_key(row.get("role"), role_names, str(line_no)))
                    if key in seen:
                        raise ValueError(translate(
                            "Duplicate date and role; first seen on line %(line)s."
                        ) % {"line": seen[key]})
                    seen[key] = line_no
                    _entry, created = _apply_row(team, row)
                except (ValueError, DjangoValidationError) as exc:
                    report.errors.append(RosterImportRowError(line_no, _format_error(exc)))
                    continue
                if created:
                    report.created += 1
                else:
                    report.updated += 1
            if report.errors:
                report.created = report.updated = 0
                raise _DryRunRollback()
            report.changes = roster_changes(before, roster_snapshot(team))
            if dry_run:
                raise _DryRunRollback()
    except _DryRunRollback:
        pass

    return report
