"""Settings transfer and retention checks at the public admin boundary."""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from core.models import BotSettings, IntakeOutcomeLog, IntakePath, Request, Team
from core.services.config_export import CURRENT_SCHEMA_VERSION, build_export_payload
from core.services.config_import import apply_config_import, parse_config_payload

pytestmark = pytest.mark.django_db


def _payload(**models):
    return {"schema_version": CURRENT_SCHEMA_VERSION, "models": models}


def _team(name="help", **kwargs):
    return Team.objects.create(trigger=name, internal_channel_id="C123ABC", created_by="test", **kwargs)


def _row(name="help", **kwargs):
    channel = "C123ABC" if name == "help" else f"C{name.upper()}"
    return dict(trigger=name, internal_channel_id=channel, created_by="test", **kwargs)


def test_new_export_restores_both_languages_and_the_closing_policy():
    _team(language="ru", auto_close_unanswered=True)
    settings = BotSettings.load()
    settings.language = "en"
    settings.save()
    backup = build_export_payload()
    assert backup["schema_version"] == 3
    Team.objects.all().delete()
    BotSettings.objects.all().delete()
    result = apply_config_import(parse_config_payload(json.dumps(backup)), dry_run=False)
    assert not result.blocked
    assert Team.objects.get().language == "ru"
    assert Team.objects.get().auto_close_unanswered is True
    assert BotSettings.load().language == "en"


def test_version_two_keeps_missing_overrides_and_supports_explicit_inheritance():
    team = _team(language="ru", auto_close_unanswered=True, sla_normal_hours=16)
    global_row = BotSettings.load()
    global_row.language = "en"
    global_row.save()
    backup = {"schema_version": 2, "models": {"team": [_row()], "bot_settings": [{"work_day_end": "17:00"}]}}
    report = apply_config_import(parse_config_payload(json.dumps(backup)), dry_run=False)
    assert not report.blocked
    team.refresh_from_db()
    assert team.language == "ru" and team.auto_close_unanswered and team.sla_normal_hours == 16
    assert BotSettings.load().language == "en"
    new = _payload(team=[_row(language="", auto_close_unanswered=False, sla_normal_hours=None)])
    assert not apply_config_import(new, dry_run=False).blocked
    team.refresh_from_db()
    assert team.language == "" and not team.auto_close_unanswered and team.sla_normal_hours is None


@pytest.mark.parametrize("bad", [
    {"sla_normal_hours": 0}, {"language": "unknown"}, {"auto_close_unanswered": "false"},
    {"is_active": "false"}, {"work_day_start": "30:15"}, {"resolution_workflow": 1},
])
def test_bad_row_rolls_back_everything_including_cache_notifications(bad):
    data = _payload(team=[_row("valid"), _row("bad", **bad)])
    with patch("core.signals.bump_version") as invalidate:
        for preview in (True, False):
            result = apply_config_import(data, dry_run=preview)
            assert result.blocked and result.row_errors
            assert not Team.objects.exists()
        invalidate.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_preview_never_invalidates_and_commit_invalidates_once():
    data = _payload(team=[_row("one"), _row("two")])
    with patch("core.signals.bump_version") as invalidate:
        report = apply_config_import(data)
        assert not report.blocked and report.created["team"] == 2
        assert not Team.objects.exists()
        invalidate.assert_not_called()
        assert not apply_config_import(data, dry_run=False).blocked
        invalidate.assert_called_once()
        invalidate.reset_mock()
        repeat = apply_config_import(data, dry_run=False)
        assert not repeat.blocked and not repeat.created and not repeat.updated
        invalidate.assert_not_called()


def test_validation_uses_the_final_combined_values_including_untouched_teams():
    global_row = BotSettings.load()
    global_row.work_day_end = "17:00"
    global_row.save()
    data = _payload(team=[_row(work_day_start="18:00")], bot_settings=[{"work_day_end": "20:00"}])
    result = apply_config_import(data, dry_run=False)
    assert not result.blocked and not result.row_errors
    assert Team.objects.get().work_day_start == "18:00"
    result = apply_config_import(_payload(bot_settings=[{"work_day_end": "16:00"}]), dry_run=False)
    assert result.blocked and "help" in str(result.row_errors)
    assert BotSettings.load().work_day_end == "20:00"


@pytest.mark.parametrize("invalid", [
    {"team": ["oops"]}, {"team": [_row(), _row()]}, {"team": {"trigger": "wrong"}},
    {"team": [dict(trigger=42)]}, {"duty_member": [{"team": 2}]},
    {"zone": [{"team": "a", "name": "x", "intake_path": "oops"}]},
    {"bot_settings": [{}, {}]}, {"unsupported": []}, {"bot_settings": [{"downtime_mode": True}]},
    {"duty_member": [{"team": "a", "slack_user_id": "U1", "is_active": "false"}]},
])
def test_invalid_shapes_return_an_admin_error_without_a_partial_import(invalid, admin_client):
    data = _payload(**invalid)
    with override("en"):
        response = admin_client.post(reverse("admin:config_import"), {"stage": "apply", "raw_text": json.dumps(data)})
    assert response.status_code == 200 and not response.context["applied"]
    assert response.context["format_error"] or response.context["report"].blocked
    assert not Team.objects.exists()


def test_preview_and_apply_do_not_accept_stale_legacy_channels(admin_client):
    team = _team()
    req = Request.objects.create(
        team=team, source_channel_id="CS", source_root_ts="1.0", source_invocation_ts="1.0", internal_thread_ts="2.0",
    )
    data = _payload(team=[dict(_row(), internal_channel_id="C456ABC")])
    Request.objects.filter(pk=req.pk).update(internal_channel_id="")
    for stage in ("preview", "apply"):
        response = admin_client.post(reverse("admin:config_import"), {"stage": stage, "raw_text": json.dumps(data)})
        assert response.context["report"].blocked and not response.context["applied"]
        team.refresh_from_db()
        assert team.internal_channel_id == "C123ABC"
    Request.objects.filter(pk=req.pk).update(internal_channel_id=team.internal_channel_id)
    result = apply_config_import(data, dry_run=False)
    team.refresh_from_db()
    req.refresh_from_db()
    assert not result.blocked and team.internal_channel_id == "C456ABC" and req.team_channel_id == "C123ABC"


def _history():
    team = _team()
    path = IntakePath.objects.create(team=team, name="Info")
    IntakeOutcomeLog.objects.create(team=team, intake_path=path, outcome_type="suggest", slack_user_id="U123")
    for index, status in enumerate(["open", "closed", "closed"]):
        req = Request.objects.create(
            team=team, source_channel_id="CS", source_root_ts=f"{index}.0", source_invocation_ts=f"{index}.0",
            author_user_id="UA", question_text="keep", status=status, resolution_workflow=True,
            closed_at=None if status == "open" else timezone.now() - timedelta(days=index),
        )
        Request.objects.filter(pk=req.pk).update(created_at=timezone.now() - timedelta(days=4))


def test_shorter_retention_requires_matching_preview_even_at_zero(admin_client):
    _history()
    defaults = BotSettings.load()
    fields = build_export_payload()["models"]["bot_settings"][0]
    url = reverse("admin:core_botsettings_change", args=[defaults.pk])
    data = {**fields, "retention_days": "1", "downtime_message": defaults.downtime_message}
    first = admin_client.post(url, data)
    assert first.status_code == 200
    form = first.context["adminform"].form
    assert "confirm_retention" in form.errors
    assert BotSettings.load().retention_days == 90
    data.update(retention_days="0", confirm_retention="1")
    assert admin_client.post(url, data).status_code == 200
    assert BotSettings.load().retention_days == 90
    data["confirm_retention"] = "0"
    assert admin_client.post(url, data).status_code == 302
    assert BotSettings.load().retention_days == 0
    assert Request.objects.filter(question_text="keep").count() == 3


def test_import_shows_whats_covered_but_does_not_clear_data(admin_client):
    _history()
    BotSettings.load()
    payload = _payload(team=[_row("second")], bot_settings=[{"retention_days": 0}])
    url = reverse("admin:config_import")
    data = {"raw_text": json.dumps(payload)}
    preview = admin_client.post(url, {**data, "stage": "preview"})
    impact = preview.context["report"].retention
    assert impact.days == 0 and impact.closed == 2 and impact.open_resolution == 1 and impact.outcomes == 1
    blocked = admin_client.post(url, {**data, "stage": "apply"})
    assert not blocked.context["applied"] and not Team.objects.filter(trigger="second").exists()
    applied = admin_client.post(url, {**data, "stage": "apply", "confirm_retention": "0"})
    assert applied.context["applied"] and Team.objects.filter(trigger="second").exists()
    assert BotSettings.load().retention_days == 0
    assert Request.objects.filter(question_text="keep").count() == 3 and IntakeOutcomeLog.objects.count() == 1

def test_config_transfer_checks_sheet_url_without_accessing_google():
    data = _payload(team=[_row(duty_sheet_url="https://docs.google.com/spreadsheets/d/abc123/edit")])
    with patch("core.services.duty.sheet_sync.check_sheet_url_live") as probe:
        for preview in (True, False):
            result = apply_config_import(data, dry_run=preview)
            assert not result.blocked, result.row_errors
        probe.assert_not_called()
    data["models"]["team"][0]["duty_sheet_url"] = "https://example.org/data"
    assert apply_config_import(data, dry_run=False).blocked


def test_unsupported_version_is_not_applied_even_outside_admin():
    result = apply_config_import({"schema_version": 1, "models": {"team": [_row()]}}, dry_run=False)
    assert result.blocked and not Team.objects.exists()


def test_unmentioned_route_fields_survive_a_partial_restore():
    team = _team()
    path = IntakePath.objects.create(team=team, name="Ask", description="Keep", is_urgent_flow=True)
    result = apply_config_import(_payload(intake_path=[{"team": team.trigger, "name": "Ask", "sort_order": 2}]),
                                 dry_run=False)
    assert not result.blocked
    path.refresh_from_db()
    assert path.sort_order == 2 and path.is_urgent_flow and path.description == "Keep"


def test_fresh_install_seeds_the_clarification_timer_only_once(settings):
    from types import SimpleNamespace

    from django.apps import apps

    from core.signals import seed_clarification_timer

    BotSettings.load()
    seed = SimpleNamespace(app_label="core", name="0005_seed_botsettings")
    timer = SimpleNamespace(app_label="core", name="0017_auto_close_clarify_and_last_clarify_at")
    args = {"sender": apps.get_app_config("core"), "using": "default", "apps": apps}
    settings.AUTO_CLOSE_CLARIFY_HOURS = 72
    seed_clarification_timer(plan=[(seed, False), (timer, False)], **args)
    assert BotSettings.load().auto_close_clarify_hours == 72
    settings.AUTO_CLOSE_CLARIFY_HOURS = 12
    for plan in ([], [(timer, False)], [(seed, True), (timer, True)]):
        seed_clarification_timer(plan=plan, **args)
        assert BotSettings.load().auto_close_clarify_hours == 72
