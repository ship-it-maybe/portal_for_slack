"""Export team and routing configuration using portable keys."""

from __future__ import annotations

from typing import Any

from django.utils import timezone

from core.models import (
    BotSettings,
    DutyCalendar,
    DutyMember,
    IntakePath,
    IntakeTemplate,
    Team,
    Zone,
)

# Version 3 adds both language overrides and the opt-in unanswered timer.
# Share this allowlist with the importer. New model fields stay local by default.
CURRENT_SCHEMA_VERSION = 3

CONFIG_FIELDS = {
    "team": (
        "trigger", "internal_channel_id", "duty_tz", "duty_sheet_url", "is_active", "resolution_workflow",
        "created_by", "language", "trigger_prefix", "sla_normal_hours", "sla_urgent_hours", "work_day_start",
        "work_day_end", "skip_weekends", "auto_close_hours", "auto_close_clarify_hours",
        "auto_close_unanswered", "rate_limit_per_user_per_min",
    ),
    "bot_settings": (
        "language", "trigger_prefix", "sla_normal_hours", "sla_urgent_hours", "work_day_start", "work_day_end",
        "skip_weekends", "auto_close_hours", "auto_close_clarify_hours", "retention_days",
        "rate_limit_per_user_per_min", "gcal_timeout_sec", "slack_department_field_id",
        "ops_alert_channel_id", "ops_alerts_enabled", "ops_digest_enabled",
    ),
    "duty_calendar": ("team", "name", "calendar_id", "shared_role", "is_default", "is_active"),
    "duty_member": ("team", "slack_user_id", "display_name", "is_active"),
    "intake_template": ("team", "key", "text"),
    "intake_path": (
        "team", "name", "description", "sort_order", "is_active", "is_urgent_flow", "outcome_type",
        "target_channel_id", "duty_role", "duty_calendar", "template",
    ),
    "zone": (
        "team", "name", "description", "intake_path", "duty_calendar", "sort_order", "is_active",
        "outcome_type", "target_channel_id", "duty_role", "template", "parent",
    ),
}
MODEL_ORDER = tuple(CONFIG_FIELDS)


def _team_ref(team: Team) -> str:
    return team.trigger


def _duty_calendar_ref(calendar: DutyCalendar | None) -> dict[str, Any] | None:
    if calendar is None:
        return None
    return {"team": calendar.team.trigger, "name": calendar.name}


def _intake_template_ref(template: IntakeTemplate | None) -> dict[str, Any] | None:
    if template is None:
        return None
    return {"team": template.team.trigger, "key": template.key}


def _intake_path_ref(path: IntakePath | None) -> dict[str, Any] | None:
    if path is None:
        return None
    return {"team": path.team.trigger, "name": path.name}


def _zone_ref(zone: Zone | None) -> dict[str, Any] | None:
    if zone is None:
        return None
    return {
        "team": zone.team.trigger,
        "intake_path": zone.intake_path.name if zone.intake_path else None,
        "name": zone.name,
    }


def _export_row(model: str, obj: Any) -> dict[str, Any]:
    references: dict[str, Any] = {
        "team": _team_ref,
        "duty_calendar": _duty_calendar_ref,
        "template": _intake_template_ref,
        "intake_path": _intake_path_ref,
        "parent": _zone_ref,
    }
    row = {}
    for name in CONFIG_FIELDS[model]:
        value = getattr(obj, name)
        row[name] = references[name](value) if name in references else value
    return row


def build_export_payload() -> dict[str, Any]:
    """Build a JSON document with configuration only. Requests and credentials stay out."""
    models: dict[str, list[dict[str, Any]]] = {name: [] for name in MODEL_ORDER}

    for team in Team.objects.order_by("trigger"):
        models["team"].append(_export_row("team", team))

    bot_settings = BotSettings.objects.filter(pk=1).first()
    if bot_settings is not None:
        models["bot_settings"].append(_export_row("bot_settings", bot_settings))

    for calendar in DutyCalendar.objects.select_related("team").order_by(
        "team__trigger", "name", "id"
    ):
        models["duty_calendar"].append(_export_row("duty_calendar", calendar))

    for member in DutyMember.objects.select_related("team").order_by(
        "team__trigger", "display_name", "slack_user_id"
    ):
        models["duty_member"].append(_export_row("duty_member", member))

    for template in IntakeTemplate.objects.select_related("team").order_by(
        "team__trigger", "key"
    ):
        models["intake_template"].append(_export_row("intake_template", template))

    for path in IntakePath.objects.select_related(
        "team", "duty_calendar", "template"
    ).order_by("team__trigger", "sort_order", "name"):
        models["intake_path"].append(_export_row("intake_path", path))

    for zone in Zone.objects.select_related(
        "team",
        "intake_path",
        "duty_calendar",
        "template",
        "parent",
        "parent__intake_path",
        "parent__team",
    ).order_by("team__trigger", "sort_order", "name"):
        models["zone"].append(_export_row("zone", zone))

    return {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "exported_at": timezone.now().isoformat(),
        "models": models,
    }
