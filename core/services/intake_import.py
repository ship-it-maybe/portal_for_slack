"""Import the intake schema (request type → domain → outcome) from a CSV file
or a pasted table (paste from Excel/Google Sheets, tab/`;`-delimited).

The format follows a typical spreadsheet export: Excel's merged-cell pattern
("first row of a group is filled, the rest are blank = same value")
is reproduced exactly for `path_name`/`path_description` — no need to
have someone repeat the value on every row.

The source file does NOT contain ready-made `outcome_type` slugs, only free
text ("go to channel", "post to duty", "open a thread") — `guess_outcome_type()`
heuristically guesses the type from keywords; anything unrecognized is
explicitly flagged (`outcome_type=None`) and blocks the whole import until an
operator tags the rows via a select in the preview (see
`dashboards.intake_schema_import_view`).

Implementation: the same `transaction.atomic()` + `raise _DryRunRollback()`
pattern as `core/services/duty/roster_import.py` (`import_roster_csv`) — a
dry run validates everything, then rolls back and writes nothing.
Re-import matches a topic by team, request type and name.
A reply belongs to its topic unless a shared template has to be split.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Max
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from core.models import IntakePath, IntakeTemplate, Team, Zone, ZoneOutcomeType


class IntakeImportFormatError(Exception):
    """The input cannot be parsed as an intake table."""


class _DryRunRollback(Exception):
    """Preview an import using the same writes as a real import."""


_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "path_name": ("path_name", "тип обращения", "куда обращаемся", "направление"),
    "path_description": ("path_description", "о чём", "о чем", "описание"),
    "zone_name": (
        "zone_name",
        "домен",
        "развилка",
        "какая тема вопроса",
        "тема вопроса",
    ),
    "outcome_raw": (
        "outcome_type",
        "outcome",
        "концовка",
        "что делаем с обращением",
    ),
    "role_or_channel": (
        "role_or_channel",
        "duty_role",
        "target_channel",
        "канал-или-роль",
        "кто отвечает",
    ),
    "template_text": (
        "template_text",
        "текст",
        "комментарий",
        "что пишем в ответе",
    ),
}

# Heuristic mapping human phrasing → technical slug.
# Order matters — first match wins. The import page example shows the same
# pairs (see `MAPPING_EXAMPLES` below and the template).
_HEURISTIC_RULES: tuple[tuple[str, str], ...] = (
    ("duty", ZoneOutcomeType.DUTY_PING),
    ("sos", ZoneOutcomeType.DUTY_PING),
    ("тред", ZoneOutcomeType.MIRROR),
    ("канал", ZoneOutcomeType.STUB_LINK),
    ("саджест", ZoneOutcomeType.SUGGEST),
    ("подборк", ZoneOutcomeType.SUGGEST),
)

MAPPING_EXAMPLES: tuple[tuple[Any, ZoneOutcomeType], ...] = (
    ('«иди в канал …» / «пиши в канал …»', ZoneOutcomeType.STUB_LINK),
    ('«пиши в duty» / «пиши в SOS»', ZoneOutcomeType.DUTY_PING),
    ('«создаём тред …»', ZoneOutcomeType.MIRROR),
    ('«саджест …» / «подборка ссылок»', ZoneOutcomeType.SUGGEST),
    (_("(empty)"), ZoneOutcomeType.MIRROR),
)

EXAMPLE_CSV = (
    "path_name,path_description,zone_name,outcome_type,role_or_channel,template_text\r\n"
    "IT support,Access and equipment requests,"
    "Account access,stub_link,C0123ABCDEF,\r\n"
    ",,Broken equipment,duty_ping,it-oncall,\r\n"
    "HR support,Vacation and document requests,Time off,duty_ping,hr-oncall,"
    "We start a thread and mention {duty_mention}\r\n"
)


def guess_outcome_type(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return ZoneOutcomeType.MIRROR
    normalized = text.lower()
    for choice in ZoneOutcomeType.values:
        if normalized == choice:
            return choice
    for keyword, outcome in _HEURISTIC_RULES:
        if keyword in normalized:
            return outcome
    return None


def _normalize_header(name: str) -> str:
    return (name or "").strip().lower()


def _match_headers(fieldnames: list[str]) -> dict[str, str | None]:
    remaining = [(f, _normalize_header(f)) for f in fieldnames]
    result: dict[str, str | None] = {}
    for canonical, aliases in _HEADER_ALIASES.items():
        found: str | None = None
        for alias in aliases:
            for original, normalized in remaining:
                if alias in normalized:
                    found = original
                    break
            if found is not None:
                break
        result[canonical] = found
        if found is not None:
            remaining = [(o, n) for o, n in remaining if o != found]
    return result


def _detect_delimiter(text: str) -> str:
    """Auto-detect the delimiter for pasted text (supports both CSV upload and
    pasted text, tab/`;`-delimited). Tab is the most reliable signal
    (Excel/Sheets copy-paste always uses tabs); `;` is a common choice for CSV
    with a Russian-locale Excel (where `,` is the decimal separator);
    otherwise fall back to comma (plain CSV)."""
    first_line = text.splitlines()[0] if text.splitlines() else ""
    if "\t" in first_line:
        return "\t"
    if first_line.count(";") > first_line.count(","):
        return ";"
    return ","


@dataclass
class ImportRow:
    line: int
    path_name: str
    path_description: str
    zone_name: str
    outcome_raw: str
    guessed_outcome_type: str | None
    outcome_type: str | None
    role_or_channel: str
    template_text: str


def parse_rows(raw_text: str) -> list[ImportRow]:
    text = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not text.strip():
        return []
    delimiter = _detect_delimiter(text)
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    fieldnames = reader.fieldnames or []
    header_map = _match_headers(list(fieldnames))
    if header_map.get("zone_name") is None:
        raise IntakeImportFormatError(
            str(
                _(
                    "Column «domain» (zone_name) not found — check the header "
                    "row against the example file."
                )
            )
        )

    rows: list[ImportRow] = []
    last_path_name = ""
    last_path_description = ""
    for line_no, raw_row in enumerate(reader, start=2):
        values = {
            canonical: ((raw_row.get(actual) or "").strip() if actual else "")
            for canonical, actual in header_map.items()
        }
        if not any(values.values()):
            continue
        if values["path_name"]:
            last_path_name = values["path_name"]
            last_path_description = values["path_description"]
        path_name = values["path_name"] or last_path_name
        path_description = values["path_description"] or last_path_description
        guess = guess_outcome_type(values["outcome_raw"])
        rows.append(
            ImportRow(
                line=line_no,
                path_name=path_name,
                path_description=path_description,
                zone_name=values["zone_name"],
                outcome_raw=values["outcome_raw"],
                guessed_outcome_type=guess,
                outcome_type=guess,
                role_or_channel=values["role_or_channel"],
                template_text=values["template_text"],
            )
        )
    return rows


def _path_groups(rows: list[ImportRow]) -> dict[str, str]:
    groups: dict[str, str] = {}
    for row in rows:
        if row.path_name and row.path_name not in groups:
            groups[row.path_name] = row.path_description
    return groups


@dataclass
class IntakeImportRowError:
    line: int
    message: str


@dataclass
class IntakeImportReport:
    dry_run: bool = False
    # Unrecognized rows block the import ENTIRELY (not a partial import) —
    # different from `row_errors` below, which only skip their own row
    # (same pattern as roster import: "one bad row shouldn't sink the valid
    # ones").
    blocked: bool = False
    created_paths: int = 0
    updated_paths: int = 0
    created_zones: int = 0
    updated_zones: int = 0
    created_templates: int = 0
    updated_templates: int = 0
    row_errors: list[IntakeImportRowError] = field(default_factory=list)
    unresolved_lines: list[int] = field(default_factory=list)
    missing_zone_names: list[str] = field(default_factory=list)


def _format_error(exc: DjangoValidationError) -> str:
    message_dict = getattr(exc, "message_dict", None)
    if message_dict:
        parts: list[str] = []
        for field_name, msgs in message_dict.items():
            for m in msgs:
                parts.append(m if field_name == "__all__" else f"{field_name}: {m}")
        return " ".join(parts)
    return " ".join(exc.messages)


def _next_path_sort_order(team: Team) -> int:
    current_max = IntakePath.objects.filter(team=team).aggregate(m=Max("sort_order"))["m"]
    return (current_max or 0) + 1


def _next_zone_sort_order(team: Team, path: IntakePath | None) -> int:
    current_max = Zone.objects.filter(team=team, intake_path=path).aggregate(
        m=Max("sort_order")
    )["m"]
    return (current_max or 0) + 1


def _reply_for_zone(zone: Zone, text: str, used_keys: set[str]) -> IntakeTemplate:
    # A template may also serve other topics or direct actions. Editing one row
    # must never change their answers, even if an old import linked them by mistake.
    current = zone.template
    if current is not None and current.team_id == zone.team_id:
        if current.text == text or (
            not current.zones.exclude(pk=zone.pk).exists()
            and not current.intake_paths.exists()
            and not (zone.outcome_type != ZoneOutcomeType.STUB_LINK
                     and current.zones.filter(outcome_type=ZoneOutcomeType.STUB_LINK).exists())
        ):
            return current

    base = slugify(zone.name, allow_unicode=False)[:64] or "outcome"
    key = base
    n = 2
    while key in used_keys:
        suffix = f"-{n}"
        key = base[: 64 - len(suffix)] + suffix
        n += 1
    return IntakeTemplate(team=zone.team, key=key)


def apply_import(team: Team, rows: list[ImportRow], dry_run: bool = True) -> IntakeImportReport:
    """Create or update the routing tree from the parsed rows."""
    report = IntakeImportReport(dry_run=dry_run)
    zone_rows = [r for r in rows if r.zone_name]
    unresolved = [r.line for r in zone_rows if r.outcome_type is None]
    report.unresolved_lines = unresolved
    if unresolved and not dry_run:
        report.blocked = True
        return report

    imported_zone_keys = {(r.path_name, r.zone_name) for r in zone_rows}

    try:
        with transaction.atomic():
            path_cache: dict[str, IntakePath] = {}
            for name, description in _path_groups(rows).items():
                existing_path = IntakePath.objects.filter(team=team, name=name).first()
                created = existing_path is None
                path = existing_path or IntakePath(team=team, name=name)
                path.description = description
                if created:
                    path.sort_order = _next_path_sort_order(team)
                try:
                    path.full_clean()
                    path.save()
                except DjangoValidationError as exc:
                    report.row_errors.append(
                        IntakeImportRowError(0, f"«{name}»: {_format_error(exc)}")
                    )
                    continue
                path_cache[name] = path
                if created:
                    report.created_paths += 1
                else:
                    report.updated_paths += 1

            used_keys = set(IntakeTemplate.objects.filter(team=team).values_list("key", flat=True))
            for row in zone_rows:
                if row.outcome_type is None:
                    continue
                zone_path = path_cache.get(row.path_name)
                if row.path_name and zone_path is None:
                    # A rejected parent must not turn a topic into a legacy standalone one.
                    continue
                existing_zone = Zone.objects.filter(
                    team=team, name=row.zone_name, intake_path=zone_path
                ).select_related("template").first()
                is_new = existing_zone is None
                zone = existing_zone or Zone(team=team, name=row.zone_name, intake_path=zone_path)
                previous_role = zone.duty_role if zone.outcome_type == ZoneOutcomeType.MIRROR else ""
                zone.outcome_type = row.outcome_type
                zone.target_channel_id = ""
                zone.duty_role = ""
                role_or_channel = row.role_or_channel.strip()
                if row.outcome_type == ZoneOutcomeType.MIRROR:
                    zone.duty_role = role_or_channel or previous_role
                elif row.outcome_type == ZoneOutcomeType.DUTY_PING and role_or_channel:
                    zone.duty_role = slugify(role_or_channel, allow_unicode=False)
                elif row.outcome_type == ZoneOutcomeType.STUB_LINK and role_or_channel:
                    zone.target_channel_id = role_or_channel

                if is_new:
                    zone.sort_order = _next_zone_sort_order(team, zone_path)
                try:
                    # Roll back the reply as well if validation of this topic fails.
                    with transaction.atomic():
                        if row.template_text:
                            tmpl = _reply_for_zone(zone, row.template_text, used_keys)
                            tmpl_created = tmpl.pk is None
                            tmpl.text = row.template_text
                            tmpl.full_clean()
                            tmpl.save()
                            zone.template = tmpl
                        zone.full_clean()
                        zone.save()
                except DjangoValidationError as exc:
                    report.row_errors.append(
                        IntakeImportRowError(row.line, _format_error(exc))
                    )
                    continue
                if row.template_text:
                    if tmpl_created:
                        used_keys.add(tmpl.key)
                        report.created_templates += 1
                    else:
                        report.updated_templates += 1
                if is_new:
                    report.created_zones += 1
                else:
                    report.updated_zones += 1

            missing = Zone.objects.filter(team=team).select_related("intake_path")
            missing_names: list[str] = []
            for z in missing:
                zone_intake_path = z.intake_path
                zone_key = (zone_intake_path.name if zone_intake_path else "", z.name)
                if zone_key in imported_zone_keys:
                    continue
                suffix = f" ({zone_intake_path.name})" if zone_intake_path else ""
                missing_names.append(z.name + suffix)
            report.missing_zone_names = missing_names

            if dry_run:
                raise _DryRunRollback()
    except _DryRunRollback:
        pass

    return report
