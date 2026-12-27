"""Restore configuration in dependency order from a versioned export."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DataError, IntegrityError, models, transaction
from django.utils.translation import gettext_lazy as _

from core.models import (
    BotSettings,
    DutyCalendar,
    DutyMember,
    IntakePath,
    IntakeTemplate,
    Team,
    Zone,
)
from core.services.config_export import CONFIG_FIELDS, CURRENT_SCHEMA_VERSION, MODEL_ORDER
from core.services.intake import validate_link_template
from core.services.retention import RetentionImpact, retention_impact
from core.services.timing_validation import TIMING_FIELDS, defer_timing_validation, validate_timing_snapshot
from core.signals import batch_settings_changes


class ConfigImportFormatError(Exception):
    """The input is not a configuration export."""


class ConfigSchemaVersionError(Exception):
    """The export uses an unsupported schema version."""


def parse_config_payload(raw_text: str) -> dict[str, Any]:
    try:
        payload = json.loads(raw_text)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ConfigImportFormatError(str(_("Not a valid JSON file: %(error)s") % {"error": exc})) from exc
    return _check_header(payload)


def _check_header(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or "schema_version" not in payload or not isinstance(payload.get("models"), dict):
        raise ConfigImportFormatError(str(_('Expected a config export JSON with "schema_version" and "models" keys.')))
    version = payload["schema_version"]
    if type(version) is not int or version not in (2, CURRENT_SCHEMA_VERSION):
        raise ConfigSchemaVersionError(str(
            _("This file uses an unsupported version. Import version 2 or %(current)s.")
            % {"current": CURRENT_SCHEMA_VERSION}
        ))
    if set(payload["models"]).difference(MODEL_ORDER):
        raise ConfigImportFormatError(str(_("The file contains an unknown configuration section.")))
    return payload


@dataclass
class ConfigImportIssue:
    model: str
    index: int
    message: str


@dataclass
class ConfigImportReport:
    dry_run: bool = False
    blocked: bool = False
    retention: RetentionImpact | None = None
    created: dict[str, int] = field(default_factory=dict)
    updated: dict[str, int] = field(default_factory=dict)
    row_errors: list[ConfigImportIssue] = field(default_factory=list)
    unresolved_refs: list[ConfigImportIssue] = field(default_factory=list)


def _format_error(exc: DjangoValidationError) -> str:
    message_dict = getattr(exc, "message_dict", None)
    if message_dict:
        parts: list[str] = []
        for field_name, msgs in message_dict.items():
            for m in msgs:
                parts.append(m if field_name == "__all__" else f"{field_name}: {m}")
        return " ".join(parts)
    return " ".join(exc.messages)


# A topic name is unique within its request type, including the legacy
# list without a request type. A calendar name can be ambiguous in old data.
_MODELS: dict[str, tuple[type[Any], tuple[str, ...]]] = {
    "team": (Team, ("trigger",)),
    "bot_settings": (BotSettings, ()),
    "duty_calendar": (DutyCalendar, ("team", "name")),
    "duty_member": (DutyMember, ("team", "slack_user_id")),
    "intake_template": (IntakeTemplate, ("team", "key")),
    "intake_path": (IntakePath, ("team", "name")),
    "zone": (Zone, ("team", "intake_path", "name")),
}
_REFERENCES = {
    "duty_calendar": "duty_calendar", "template": "intake_template",
    "intake_path": "intake_path", "parent": "zone",
}


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_value(model: type[Any], name: str, value: Any, team: str | None) -> bool:
    field = model._meta.get_field(name)
    if value is None:
        return bool(field.null)
    if name in _REFERENCES:
        _, keys = _MODELS[_REFERENCES[name]]
        if not isinstance(value, dict) or set(value) != set(keys) or value["team"] != team:
            return False
        return all(_nonempty(value[k]) or (k == "intake_path" and value[k] is None) for k in keys)
    if isinstance(field, models.BooleanField):
        return type(value) is bool
    if isinstance(field, models.IntegerField):
        return type(value) is int
    return isinstance(value, str) and "\x00" not in value


def _check_rows(data: dict[str, Any], report: ConfigImportReport) -> None:
    for section, rows in data.items():
        model, keys = _MODELS[section]
        if not isinstance(rows, list):
            report.row_errors.append(ConfigImportIssue(section, 0, str(_("Expected a list of rows."))))
            continue
        seen = set()
        for index, row in enumerate(rows):
            if not isinstance(row, dict) or set(row).difference(CONFIG_FIELDS[section]):
                error = str(_("Expected a settings row with known fields."))
            elif invalid := [k for k, val in row.items() if not _valid_value(model, k, val, row.get("team"))]:
                error = str(_("Check the value or reference for %(fields)s.") % {"fields": ", ".join(invalid)})
            elif missing := [k for k in keys if k != "intake_path" and not _nonempty(row.get(k))]:
                error = str(_("Missing required fields: %(fields)s.") % {"fields": ", ".join(missing)})
            else:
                key = tuple(row.get(k) for k in keys if k != "intake_path")
                if section == "zone":
                    key += ((row.get("intake_path") or {}).get("name"),)
                if section == "team":
                    key = (row["trigger"].strip().lower(),)
                if key not in seen:
                    seen.add(key)
                    continue
                error = str(_("This file has two rows for the same item."))
            report.row_errors.append(ConfigImportIssue(section, index, error))


def _resolve(name: str, value: Any) -> Any:
    if name == "team":
        return Team.objects.get(trigger=value)
    if name not in _REFERENCES or value is None:
        return value
    model, _keys = _MODELS[_REFERENCES[name]]
    lookup = dict(value)
    lookup["team__trigger"] = lookup.pop("team")
    if name == "parent" and lookup.get("intake_path") is not None:
        lookup["intake_path__name"] = lookup.pop("intake_path")
    return model.objects.get(**lookup)


def _restore_row(section: str, row: dict[str, Any], report: ConfigImportReport) -> Any:
    model, keys = _MODELS[section]
    fields = {k: _resolve(k, v) for k, v in row.items()}
    if section == "team":
        fields["trigger"] = fields["trigger"].strip().lower()
    lookup = {k: fields.pop(k, None) for k in keys} if keys else {"pk": 1}
    try:
        instance = model.objects.select_for_update().get(**lookup)
    except model.DoesNotExist:
        instance = model(**lookup)
    new = instance._state.adding
    before = {name: getattr(instance, name) for name in fields}
    for name, value in fields.items():
        setattr(instance, name, value)
    instance.full_clean()
    if new or any(getattr(instance, k) != v for k, v in before.items()):
        instance.save()
        changes = report.created if new else report.updated
        changes[section] = changes.get(section, 0) + 1
    return instance


def apply_config_import(
    payload: dict[str, Any], dry_run: bool = True, *, confirmed_retention: str | None = None,
) -> ConfigImportReport:
    """Preview and apply share validation. No writes survive an error or a preview."""
    report = ConfigImportReport(dry_run=dry_run)
    try:
        data = _check_header(payload)["models"]
    except (ConfigImportFormatError, ConfigSchemaVersionError) as exc:
        report.blocked = True
        report.row_errors.append(ConfigImportIssue("config", 0, str(exc)))
        return report
    _check_rows(data, report)
    if report.row_errors:
        report.blocked = True
        return report

    with transaction.atomic(), batch_settings_changes(), defer_timing_validation():
        current = BotSettings.objects.select_for_update().filter(pk=1).first() or BotSettings()
        list(Team.objects.select_for_update().order_by("pk").values_list("pk", flat=True))
        templates = []
        for section in MODEL_ORDER:
            rows = list(enumerate(data.get(section, [])))
            if section == "zone":
                rows.sort(key=lambda item: bool(item[1].get("parent")))
            if section == "duty_calendar":
                # Clear the previous default before assigning its replacement.
                rows.sort(key=lambda item: bool(item[1].get("is_default")))
            for index, row in rows:
                try:
                    with transaction.atomic():
                        instance = _restore_row(section, row, report)
                except ObjectDoesNotExist:
                    report.unresolved_refs.append(ConfigImportIssue(
                        section, index, str(_("Referenced team, calendar, reply or topic not found.")),
                    ))
                except MultipleObjectsReturned:
                    report.row_errors.append(ConfigImportIssue(
                        section, index, str(_("Several records match this row. Give them distinct names first.")),
                    ))
                except DjangoValidationError as exc:
                    report.row_errors.append(ConfigImportIssue(section, index, _format_error(exc)))
                except (ValueError, OverflowError, DataError, IntegrityError):
                    report.row_errors.append(ConfigImportIssue(
                        section, index, str(_("Check the field values, times and unique names in this row.")),
                    ))
                else:
                    if section == "intake_template":
                        templates.append((index, instance))
                    if section == "bot_settings" and instance.retention_days < current.retention_days:
                        report.retention = retention_impact(instance.retention_days)

        # An earlier row can change a shared reply or a global default. Validate
        # the final set, including routes and teams omitted from the file.
        for index, template in templates:
            try:
                validate_link_template(template)
            except DjangoValidationError as exc:
                report.row_errors.append(ConfigImportIssue("intake_template", index, _format_error(exc)))
        try:
            validate_timing_snapshot(
                BotSettings.objects.filter(pk=1).first() or {},
                Team.objects.values("trigger", *TIMING_FIELDS),
            )
        except DjangoValidationError as exc:
            report.row_errors.append(ConfigImportIssue("bot_settings", 0, _format_error(exc)))
        if report.retention and not dry_run and confirmed_retention != str(report.retention.days):
            report.row_errors.append(ConfigImportIssue(
                "bot_settings", 0, str(_("Review the shorter retention period and confirm it.")),
            ))
        report.blocked = bool(report.row_errors or report.unresolved_refs)
        if report.blocked:
            report.created.clear()
            report.updated.clear()
        if dry_run or report.blocked:
            transaction.set_rollback(True)
    return report
