"""Restore configuration in dependency order from a versioned export."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from core.models import (
    BotSettings,
    DutyCalendar,
    DutyMember,
    IntakePath,
    IntakeTemplate,
    Team,
    Zone,
    ZoneOutcomeType,
)
from core.services.config_export import CURRENT_SCHEMA_VERSION


class ConfigImportFormatError(Exception):
    """The input is not a configuration export."""


class ConfigSchemaVersionError(Exception):
    """The export uses an unsupported schema version."""


class _DryRunRollback(Exception):
    """Let the preview use the real import and roll back the transaction."""


def parse_config_payload(raw_text: str) -> dict[str, Any]:
    """Validate the schema version and model data before writing."""
    try:
        payload = json.loads(raw_text)
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError) as exc:
        raise ConfigImportFormatError(
            str(_("Not a valid JSON file: %(error)s") % {"error": exc})
        ) from exc
    if (
        not isinstance(payload, dict)
        or "models" not in payload
        or "schema_version" not in payload
        or not isinstance(payload["models"], dict)
    ):
        raise ConfigImportFormatError(
            str(_('Expected a config export JSON with "schema_version" and "models" keys.'))
        )
    version = payload.get("schema_version")
    if version != CURRENT_SCHEMA_VERSION:
        raise ConfigSchemaVersionError(
            str(
                _(
                    "File schema_version=%(file)s does not match the app's "
                    "current %(current)s — export again from a matching app "
                    "version."
                )
                % {"file": version, "current": CURRENT_SCHEMA_VERSION}
            )
        )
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


def _upsert(
    model_cls: type[Any],
    lookup: dict[str, Any],
    values: dict[str, Any],
    model_name: str,
    index: int,
    report: ConfigImportReport,
) -> Any | None:
    """Identify rows by natural key so imports work across databases."""
    existing = model_cls.objects.filter(**lookup).first()
    is_new = existing is None
    obj = existing or model_cls(**lookup)
    for attr, value in values.items():
        setattr(obj, attr, value)
    try:
        obj.full_clean()
        obj.save()
    except DjangoValidationError as exc:
        report.row_errors.append(ConfigImportIssue(model_name, index, _format_error(exc)))
        return None
    if is_new:
        report.created[model_name] = report.created.get(model_name, 0) + 1
    else:
        report.updated[model_name] = report.updated.get(model_name, 0) + 1
    return obj


def _find_team(cache: dict[str, Team], trigger: str) -> Team | None:
    if trigger in cache:
        return cache[trigger]
    team = Team.objects.filter(trigger=trigger).first()
    if team is not None:
        cache[trigger] = team
    return team


def _resolve_team(
    trigger_raw: Any,
    cache: dict[str, Team],
    model_name: str,
    index: int,
    report: ConfigImportReport,
) -> Team | None:
    trigger = (trigger_raw or "").strip()
    if not trigger:
        report.row_errors.append(ConfigImportIssue(model_name, index, str(_('Missing "team".'))))
        return None
    team = _find_team(cache, trigger)
    if team is None:
        report.unresolved_refs.append(
            ConfigImportIssue(
                model_name, index, str(_('Unknown team "%(trigger)s".') % {"trigger": trigger})
            )
        )
        return None
    return team


def _resolve_duty_calendar_ref(
    ref: dict[str, Any] | None,
    cache: dict[tuple[str, str], DutyCalendar],
    model_name: str,
    index: int,
    report: ConfigImportReport,
) -> tuple[DutyCalendar | None, bool]:
    if not ref:
        return None, True
    trigger = (ref.get("team") or "").strip()
    name = (ref.get("name") or "").strip()
    cache_key = (trigger, name)
    if cache_key in cache:
        return cache[cache_key], True
    calendar = DutyCalendar.objects.filter(team__trigger=trigger, name=name).first()
    if calendar is None:
        report.unresolved_refs.append(
            ConfigImportIssue(
                model_name,
                index,
                str(
                    _('Unknown duty calendar "%(name)s" for team "%(team)s".')
                    % {"name": name, "team": trigger}
                ),
            )
        )
        return None, False
    cache[cache_key] = calendar
    return calendar, True


def _resolve_intake_template_ref(
    ref: dict[str, Any] | None,
    cache: dict[tuple[str, str], IntakeTemplate],
    model_name: str,
    index: int,
    report: ConfigImportReport,
) -> tuple[IntakeTemplate | None, bool]:
    if not ref:
        return None, True
    trigger = (ref.get("team") or "").strip()
    key_val = (ref.get("key") or "").strip()
    cache_key = (trigger, key_val)
    if cache_key in cache:
        return cache[cache_key], True
    template = IntakeTemplate.objects.filter(team__trigger=trigger, key=key_val).first()
    if template is None:
        report.unresolved_refs.append(
            ConfigImportIssue(
                model_name,
                index,
                str(
                    _('Unknown outcome template "%(key)s" for team "%(team)s".')
                    % {"key": key_val, "team": trigger}
                ),
            )
        )
        return None, False
    cache[cache_key] = template
    return template, True


def _resolve_intake_path_ref(
    ref: dict[str, Any] | None,
    cache: dict[tuple[str, str], IntakePath],
    model_name: str,
    index: int,
    report: ConfigImportReport,
) -> tuple[IntakePath | None, bool]:
    if not ref:
        return None, True
    trigger = (ref.get("team") or "").strip()
    name = (ref.get("name") or "").strip()
    cache_key = (trigger, name)
    if cache_key in cache:
        return cache[cache_key], True
    path = IntakePath.objects.filter(team__trigger=trigger, name=name).first()
    if path is None:
        report.unresolved_refs.append(
            ConfigImportIssue(
                model_name,
                index,
                str(
                    _('Unknown request type "%(name)s" for team "%(team)s".')
                    % {"name": name, "team": trigger}
                ),
            )
        )
        return None, False
    cache[cache_key] = path
    return path, True


def _resolve_zone_ref(
    ref: dict[str, Any] | None,
    cache: dict[tuple[str, str | None, str], Zone],
    model_name: str,
    index: int,
    report: ConfigImportReport,
) -> tuple[Zone | None, bool]:
    if not ref:
        return None, True
    trigger = (ref.get("team") or "").strip()
    path_name = ref.get("intake_path")
    name = (ref.get("name") or "").strip()
    cache_key = (trigger, path_name, name)
    if cache_key in cache:
        return cache[cache_key], True
    qs = Zone.objects.filter(team__trigger=trigger, name=name)
    qs = qs.filter(intake_path__name=path_name) if path_name else qs.filter(intake_path__isnull=True)
    zone = qs.first()
    if zone is None:
        report.unresolved_refs.append(
            ConfigImportIssue(
                model_name,
                index,
                str(
                    _("Unknown topic \"%(name)s\" for team \"%(team)s\".")
                    % {"name": name, "team": trigger}
                ),
            )
        )
        return None, False
    cache[cache_key] = zone
    return zone, True


def _apply_team_rows(
    rows: list[dict[str, Any]], report: ConfigImportReport, cache: dict[str, Team]
) -> None:
    for index, row in enumerate(rows):
        trigger = (row.get("trigger") or "").strip()
        if not trigger:
            report.row_errors.append(ConfigImportIssue("team", index, str(_('Missing "trigger".'))))
            continue
        if "resolution_workflow" in row and not isinstance(row["resolution_workflow"], bool):
            report.row_errors.append(ConfigImportIssue(
                "team", index, str(_("The resolution workflow must be true or false.")),
            ))
            report.blocked = True
            continue
        obj = _upsert(
            Team,
            {"trigger": trigger},
            {
                "internal_channel_id": row.get("internal_channel_id") or "",
                "duty_tz": row.get("duty_tz") or "UTC",
                "duty_sheet_url": row.get("duty_sheet_url") or "",
                "is_active": bool(row.get("is_active", True)),
                **({"resolution_workflow": row["resolution_workflow"]} if "resolution_workflow" in row else {}),
                "created_by": row.get("created_by") or "",
                "trigger_prefix": row.get("trigger_prefix") or "",
                "sla_normal_hours": row.get("sla_normal_hours"),
                "sla_urgent_hours": row.get("sla_urgent_hours"),
                "work_day_start": row.get("work_day_start") or "",
                "work_day_end": row.get("work_day_end") or "",
                "skip_weekends": row.get("skip_weekends"),
                "auto_close_hours": row.get("auto_close_hours"),
                "auto_close_clarify_hours": row.get("auto_close_clarify_hours"),
                "rate_limit_per_user_per_min": row.get("rate_limit_per_user_per_min"),
            },
            "team",
            index,
            report,
        )
        if obj is not None:
            cache[trigger] = obj


def _apply_bot_settings_rows(rows: list[dict[str, Any]], report: ConfigImportReport) -> None:
    for index, row in enumerate(rows):
        _upsert(
            BotSettings,
            {"pk": 1},
            {
                "trigger_prefix": row.get("trigger_prefix") or "!",
                "sla_normal_hours": row.get("sla_normal_hours", 24),
                "sla_urgent_hours": row.get("sla_urgent_hours", 4),
                "work_day_start": row.get("work_day_start") or "10:00",
                "work_day_end": row.get("work_day_end") or "19:00",
                "skip_weekends": bool(row.get("skip_weekends", True)),
                "auto_close_hours": row.get("auto_close_hours", 48),
                "auto_close_clarify_hours": row.get("auto_close_clarify_hours", 24),
                "retention_days": row.get("retention_days", 90),
                "rate_limit_per_user_per_min": row.get("rate_limit_per_user_per_min", 10),
                "gcal_timeout_sec": row.get("gcal_timeout_sec", 5),
                "slack_department_field_id": row.get("slack_department_field_id") or "",
                "ops_alert_channel_id": row.get("ops_alert_channel_id") or "",
                "ops_alerts_enabled": bool(row.get("ops_alerts_enabled", False)),
                "ops_digest_enabled": bool(row.get("ops_digest_enabled", False)),
            },
            "bot_settings",
            index,
            report,
        )


def _apply_duty_calendar_rows(
    rows: list[dict[str, Any]],
    report: ConfigImportReport,
    team_cache: dict[str, Team],
    calendar_cache: dict[tuple[str, str], DutyCalendar],
) -> None:
    for index, row in enumerate(rows):
        team = _resolve_team(row.get("team"), team_cache, "duty_calendar", index, report)
        if team is None:
            continue
        name = (row.get("name") or "").strip()
        if not name:
            report.row_errors.append(
                ConfigImportIssue("duty_calendar", index, str(_('Missing "name".')))
            )
            continue
        obj = _upsert(
            DutyCalendar,
            {"team": team, "name": name},
            {
                "calendar_id": row.get("calendar_id") or "",
                "is_default": bool(row.get("is_default", False)),
                "is_active": bool(row.get("is_active", True)),
            },
            "duty_calendar",
            index,
            report,
        )
        if obj is not None:
            calendar_cache[(team.trigger, name)] = obj


def _apply_duty_member_rows(
    rows: list[dict[str, Any]], report: ConfigImportReport, team_cache: dict[str, Team]
) -> None:
    for index, row in enumerate(rows):
        team = _resolve_team(row.get("team"), team_cache, "duty_member", index, report)
        if team is None:
            continue
        slack_user_id = (row.get("slack_user_id") or "").strip()
        if not slack_user_id:
            report.row_errors.append(
                ConfigImportIssue("duty_member", index, str(_('Missing "slack_user_id".')))
            )
            continue
        _upsert(
            DutyMember,
            {"team": team, "slack_user_id": slack_user_id},
            {
                "display_name": row.get("display_name") or "",
                "is_active": bool(row.get("is_active", True)),
            },
            "duty_member",
            index,
            report,
        )


def _apply_intake_template_rows(
    rows: list[dict[str, Any]],
    report: ConfigImportReport,
    team_cache: dict[str, Team],
    template_cache: dict[tuple[str, str], IntakeTemplate],
) -> None:
    for index, row in enumerate(rows):
        team = _resolve_team(row.get("team"), team_cache, "intake_template", index, report)
        if team is None:
            continue
        key_val = (row.get("key") or "").strip()
        if not key_val:
            report.row_errors.append(
                ConfigImportIssue("intake_template", index, str(_('Missing "key".')))
            )
            continue
        obj = _upsert(
            IntakeTemplate,
            {"team": team, "key": key_val},
            {"text": row.get("text") or ""},
            "intake_template",
            index,
            report,
        )
        if obj is not None:
            template_cache[(team.trigger, key_val)] = obj


def _apply_intake_path_rows(
    rows: list[dict[str, Any]],
    report: ConfigImportReport,
    team_cache: dict[str, Team],
    calendar_cache: dict[tuple[str, str], DutyCalendar],
    template_cache: dict[tuple[str, str], IntakeTemplate],
    path_cache: dict[tuple[str, str], IntakePath],
) -> None:
    for index, row in enumerate(rows):
        team = _resolve_team(row.get("team"), team_cache, "intake_path", index, report)
        if team is None:
            continue
        name = (row.get("name") or "").strip()
        if not name:
            report.row_errors.append(ConfigImportIssue("intake_path", index, str(_('Missing "name".'))))
            continue
        calendar, cal_ok = _resolve_duty_calendar_ref(
            row.get("duty_calendar"), calendar_cache, "intake_path", index, report
        )
        template, tmpl_ok = _resolve_intake_template_ref(
            row.get("template"), template_cache, "intake_path", index, report
        )
        if not (cal_ok and tmpl_ok):
            continue
        obj = _upsert(
            IntakePath,
            {"team": team, "name": name},
            {
                "description": row.get("description") or "",
                "sort_order": row.get("sort_order", 0),
                "is_active": bool(row.get("is_active", True)),
                "is_urgent_flow": bool(row.get("is_urgent_flow", False)),
                "outcome_type": row.get("outcome_type") or "",
                "target_channel_id": row.get("target_channel_id") or "",
                "duty_role": row.get("duty_role") or "",
                "duty_calendar": calendar,
                "template": template,
            },
            "intake_path",
            index,
            report,
        )
        if obj is not None:
            path_cache[(team.trigger, name)] = obj


def _apply_zone_rows_pass1(
    rows: list[dict[str, Any]],
    report: ConfigImportReport,
    team_cache: dict[str, Team],
    path_cache: dict[tuple[str, str], IntakePath],
    calendar_cache: dict[tuple[str, str], DutyCalendar],
    template_cache: dict[tuple[str, str], IntakeTemplate],
    zone_cache: dict[tuple[str, str | None, str], Zone],
) -> list[Zone | None]:
    """Create zones before linking parents that may appear later in the file."""
    results: list[Zone | None] = []
    for index, row in enumerate(rows):
        team = _resolve_team(row.get("team"), team_cache, "zone", index, report)
        if team is None:
            results.append(None)
            continue
        name = (row.get("name") or "").strip()
        if not name:
            report.row_errors.append(ConfigImportIssue("zone", index, str(_('Missing "name".'))))
            results.append(None)
            continue
        path_obj, path_ok = _resolve_intake_path_ref(
            row.get("intake_path"), path_cache, "zone", index, report
        )
        calendar, cal_ok = _resolve_duty_calendar_ref(
            row.get("duty_calendar"), calendar_cache, "zone", index, report
        )
        template, tmpl_ok = _resolve_intake_template_ref(
            row.get("template"), template_cache, "zone", index, report
        )
        if not (path_ok and cal_ok and tmpl_ok):
            results.append(None)
            continue
        obj = _upsert(
            Zone,
            {"team": team, "name": name, "intake_path": path_obj},
            {
                "description": row.get("description") or "",
                "duty_calendar": calendar,
                "sort_order": row.get("sort_order", 0),
                "is_active": bool(row.get("is_active", True)),
                "outcome_type": row.get("outcome_type") or ZoneOutcomeType.MIRROR,
                "target_channel_id": row.get("target_channel_id") or "",
                "duty_role": row.get("duty_role") or "",
                "template": template,
            },
            "zone",
            index,
            report,
        )
        results.append(obj)
        if obj is not None:
            zone_cache[(team.trigger, path_obj.name if path_obj else None, name)] = obj
    return results


def _apply_zone_rows_pass2_parents(
    rows: list[dict[str, Any]],
    zone_objs: list[Zone | None],
    report: ConfigImportReport,
    zone_cache: dict[tuple[str, str | None, str], Zone],
) -> None:
    for index, (row, zone_obj) in enumerate(zip(rows, zone_objs)):
        if zone_obj is None:
            continue
        parent_obj, ok = _resolve_zone_ref(row.get("parent"), zone_cache, "zone", index, report)
        if not ok:
            continue
        new_parent_id = parent_obj.id if parent_obj is not None else None
        if zone_obj.parent_id == new_parent_id:
            continue
        zone_obj.parent = parent_obj
        try:
            zone_obj.full_clean()
            zone_obj.save(update_fields=["parent"])
        except DjangoValidationError as exc:
            report.row_errors.append(ConfigImportIssue("zone", index, _format_error(exc)))


def apply_config_import(payload: dict[str, Any], dry_run: bool = True) -> ConfigImportReport:
    """Apply all model changes in one transaction."""
    report = ConfigImportReport(dry_run=dry_run)
    models_payload = payload.get("models", {})

    try:
        with transaction.atomic():
            team_cache: dict[str, Team] = {}
            calendar_cache: dict[tuple[str, str], DutyCalendar] = {}
            template_cache: dict[tuple[str, str], IntakeTemplate] = {}
            path_cache: dict[tuple[str, str], IntakePath] = {}
            zone_cache: dict[tuple[str, str | None, str], Zone] = {}

            _apply_team_rows(models_payload.get("team", []), report, team_cache)
            _apply_bot_settings_rows(models_payload.get("bot_settings", []), report)
            _apply_duty_calendar_rows(
                models_payload.get("duty_calendar", []), report, team_cache, calendar_cache
            )
            _apply_duty_member_rows(models_payload.get("duty_member", []), report, team_cache)
            _apply_intake_template_rows(
                models_payload.get("intake_template", []), report, team_cache, template_cache
            )
            _apply_intake_path_rows(
                models_payload.get("intake_path", []),
                report,
                team_cache,
                calendar_cache,
                template_cache,
                path_cache,
            )
            zone_rows = models_payload.get("zone", [])
            zone_objs = _apply_zone_rows_pass1(
                zone_rows,
                report,
                team_cache,
                path_cache,
                calendar_cache,
                template_cache,
                zone_cache,
            )
            _apply_zone_rows_pass2_parents(zone_rows, zone_objs, report, zone_cache)

            report.blocked = report.blocked or bool(report.unresolved_refs)
            if dry_run or report.blocked:
                raise _DryRunRollback()
    except _DryRunRollback:
        pass

    return report
