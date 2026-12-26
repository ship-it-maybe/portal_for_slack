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

# v1→v2: the legacy questionnaire subsystem (FormField/FormFieldOption/
# FormRule/FormRuleCondition) was removed; departments (Zone.parent) now
# handle routing instead of the questionnaire. Bumping the version makes
# importing an old file fail loudly instead of silently importing incorrectly
# (see `config_import`).
CURRENT_SCHEMA_VERSION = 2

MODEL_ORDER: tuple[str, ...] = (
    "team",
    "bot_settings",
    "duty_calendar",
    "duty_member",
    "intake_template",
    "intake_path",
    "zone",
)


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


def _export_team(team: Team) -> dict[str, Any]:
    return {
        "trigger": team.trigger,
        "internal_channel_id": team.internal_channel_id,
        "duty_tz": team.duty_tz,
        "duty_sheet_url": team.duty_sheet_url,
        "is_active": team.is_active,
        "resolution_workflow": team.resolution_workflow,
        "created_by": team.created_by,
        "trigger_prefix": team.trigger_prefix,
        "sla_normal_hours": team.sla_normal_hours,
        "sla_urgent_hours": team.sla_urgent_hours,
        "work_day_start": team.work_day_start,
        "work_day_end": team.work_day_end,
        "skip_weekends": team.skip_weekends,
        "auto_close_hours": team.auto_close_hours,
        "auto_close_clarify_hours": team.auto_close_clarify_hours,
        "rate_limit_per_user_per_min": team.rate_limit_per_user_per_min,
    }


def _export_bot_settings(settings_obj: BotSettings) -> dict[str, Any]:
    return {
        "trigger_prefix": settings_obj.trigger_prefix,
        "sla_normal_hours": settings_obj.sla_normal_hours,
        "sla_urgent_hours": settings_obj.sla_urgent_hours,
        "work_day_start": settings_obj.work_day_start,
        "work_day_end": settings_obj.work_day_end,
        "skip_weekends": settings_obj.skip_weekends,
        "auto_close_hours": settings_obj.auto_close_hours,
        "auto_close_clarify_hours": settings_obj.auto_close_clarify_hours,
        "retention_days": settings_obj.retention_days,
        "rate_limit_per_user_per_min": settings_obj.rate_limit_per_user_per_min,
        "gcal_timeout_sec": settings_obj.gcal_timeout_sec,
        "slack_department_field_id": settings_obj.slack_department_field_id,
        "ops_alert_channel_id": settings_obj.ops_alert_channel_id,
        "ops_alerts_enabled": settings_obj.ops_alerts_enabled,
        "ops_digest_enabled": settings_obj.ops_digest_enabled,
    }


def _export_duty_calendar(calendar: DutyCalendar) -> dict[str, Any]:
    return {
        "team": _team_ref(calendar.team),
        "name": calendar.name,
        "calendar_id": calendar.calendar_id,
        "is_default": calendar.is_default,
        "is_active": calendar.is_active,
    }


def _export_duty_member(member: DutyMember) -> dict[str, Any]:
    return {
        "team": _team_ref(member.team),
        "slack_user_id": member.slack_user_id,
        "display_name": member.display_name,
        "is_active": member.is_active,
    }


def _export_intake_template(template: IntakeTemplate) -> dict[str, Any]:
    return {
        "team": _team_ref(template.team),
        "key": template.key,
        "text": template.text,
    }


def _export_intake_path(path: IntakePath) -> dict[str, Any]:
    return {
        "team": _team_ref(path.team),
        "name": path.name,
        "description": path.description,
        "sort_order": path.sort_order,
        "is_active": path.is_active,
        "is_urgent_flow": path.is_urgent_flow,
        "outcome_type": path.outcome_type,
        "target_channel_id": path.target_channel_id,
        "duty_role": path.duty_role,
        "duty_calendar": _duty_calendar_ref(path.duty_calendar),
        "template": _intake_template_ref(path.template),
    }


def _export_zone(zone: Zone) -> dict[str, Any]:
    return {
        "team": _team_ref(zone.team),
        "name": zone.name,
        "description": zone.description,
        "intake_path": _intake_path_ref(zone.intake_path),
        "duty_calendar": _duty_calendar_ref(zone.duty_calendar),
        "sort_order": zone.sort_order,
        "is_active": zone.is_active,
        "outcome_type": zone.outcome_type,
        "target_channel_id": zone.target_channel_id,
        "duty_role": zone.duty_role,
        "template": _intake_template_ref(zone.template),
        "parent": _zone_ref(zone.parent),
    }


def build_export_payload() -> dict[str, Any]:
    """Build a JSON document with configuration only. Requests and credentials stay out."""
    models: dict[str, list[dict[str, Any]]] = {name: [] for name in MODEL_ORDER}

    for team in Team.objects.order_by("trigger"):
        models["team"].append(_export_team(team))

    bot_settings = BotSettings.objects.filter(pk=1).first()
    if bot_settings is not None:
        models["bot_settings"].append(_export_bot_settings(bot_settings))

    for calendar in DutyCalendar.objects.select_related("team").order_by(
        "team__trigger", "name", "id"
    ):
        models["duty_calendar"].append(_export_duty_calendar(calendar))

    for member in DutyMember.objects.select_related("team").order_by(
        "team__trigger", "display_name", "slack_user_id"
    ):
        models["duty_member"].append(_export_duty_member(member))

    for template in IntakeTemplate.objects.select_related("team").order_by(
        "team__trigger", "key"
    ):
        models["intake_template"].append(_export_intake_template(template))

    for path in IntakePath.objects.select_related(
        "team", "duty_calendar", "template"
    ).order_by("team__trigger", "sort_order", "name"):
        models["intake_path"].append(_export_intake_path(path))

    for zone in Zone.objects.select_related(
        "team",
        "intake_path",
        "duty_calendar",
        "template",
        "parent",
        "parent__intake_path",
        "parent__team",
    ).order_by("team__trigger", "sort_order", "name"):
        models["zone"].append(_export_zone(zone))

    return {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "exported_at": timezone.now().isoformat(),
        "models": models,
    }
