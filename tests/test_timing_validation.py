"""Effective deadline settings are validated at every write boundary."""

import pytest
from django.core.exceptions import ValidationError

from core.models import BotSettings, Team
from core.team_management import TeamForm

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("field", ["sla_normal_hours", "sla_urgent_hours"])
@pytest.mark.parametrize("action", ["save", "preview"])
def test_team_form_rejects_zero_deadline_for_save_and_preview(field, action):
    form = TeamForm({
        "action": action, "trigger": "help", "internal_channel_id": "C0123ABCDEF",
        "duty_tz": "UTC", field: "0",
    })
    assert not form.is_valid()
    assert field in form.errors


@pytest.mark.parametrize("field", ["sla_normal_hours", "sla_urgent_hours"])
def test_model_save_rejects_zero_deadline(field):
    team = Team(trigger="help", internal_channel_id="C0123ABCDEF", created_by="test", **{field: 0})
    with pytest.raises(ValidationError) as error:
        team.save()
    assert field in error.value.message_dict
    assert not Team.objects.exists()


@pytest.mark.parametrize("field", ["sla_normal_hours", "sla_urgent_hours"])
def test_global_model_save_rejects_zero_deadline(field):
    settings = BotSettings.load()
    setattr(settings, field, 0)
    with pytest.raises(ValidationError) as error:
        settings.save()
    assert field in error.value.message_dict


def test_global_save_rejects_window_that_breaks_inherited_team_end():
    settings = BotSettings.load()
    settings.work_day_end = "19:00"
    settings.save()
    Team.objects.create(trigger="late", internal_channel_id="C0123ABCDEF", created_by="test",
                        work_day_start="16:00")
    settings.work_day_end = "15:00"
    with pytest.raises(ValidationError) as error:
        settings.save()
    assert "work_day_end" in error.value.message_dict
    assert "late" in str(error.value)
    assert BotSettings.load().work_day_end == "19:00"


@pytest.mark.parametrize("field", ["sla_normal_hours", "sla_urgent_hours"])
@pytest.mark.parametrize("value", ["", "1", "24"])
@pytest.mark.parametrize("action", ["save", "preview"])
def test_positive_and_inherited_deadlines_pass_both_form_actions(field, value, action):
    form = TeamForm({
        "action": action, "trigger": "help", "internal_channel_id": "C0123ABCDEF",
        "duty_tz": "UTC", field: value,
    })
    assert form.is_valid(), form.errors
    assert getattr(form.instance, field) == (int(value) if value else None)


def test_global_admin_reports_affected_team_on_window_fields():
    from core.admin import BotSettingsAdminForm

    settings = BotSettings.load()
    Team.objects.create(trigger="late", internal_channel_id="C0123ABCDEF", created_by="test",
                        work_day_start="16:00")
    values = {field.name: getattr(settings, field.name) for field in settings._meta.fields
              if field.editable}
    values["work_day_end"] = "15:00"
    form = BotSettingsAdminForm(values, instance=settings)
    assert not form.is_valid()
    assert "work_day_end" in form.errors
    assert "late" in str(form.errors["work_day_end"])


@pytest.mark.parametrize("field", ["work_day_start", "work_day_end"])
def test_malformed_work_times_have_field_errors(field):
    form = TeamForm({"trigger": "help", "internal_channel_id": "C0123ABCDEF", "duty_tz": "UTC", field: "99:00"})
    assert not form.is_valid()
    assert field in form.errors


def test_team_validation_reads_uncached_inherited_values():
    from core.services.settings_resolver import get_setting

    BotSettings.load()
    assert get_setting("work_day_end") == "19:00"
    assert BotSettings.objects.filter(pk=1).update(work_day_end="15:00") == 1
    team = Team(trigger="late", internal_channel_id="C0123ABCDEF", created_by="test", work_day_start="16:00")
    with pytest.raises(ValidationError):
        team.save()


def test_combined_configuration_validation_uses_final_values_and_deferral_restores():
    from django.db import transaction

    from core.services.timing_validation import defer_timing_validation, validate_timing_snapshot

    team = Team.objects.create(trigger="late", internal_channel_id="C0123ABCDEF", created_by="test",
                               work_day_start="16:00")
    settings = BotSettings.load()
    settings.work_day_end = "15:00"
    team.work_day_start = "14:00"
    validate_timing_snapshot(settings, [team])
    with transaction.atomic(), defer_timing_validation():
        settings.full_clean()
        settings.save()
        team.save()
    assert BotSettings.load().work_day_end == "15:00"
    team.work_day_start = "16:00"
    with pytest.raises(ValidationError):
        team.save()
    with pytest.raises(ValidationError):
        with defer_timing_validation():
            validate_timing_snapshot(settings, [team])


def test_unrelated_global_save_does_not_revalidate_legacy_teams(monkeypatch):
    settings = BotSettings.load()
    team = Team.objects.create(trigger="old", internal_channel_id="C0123ABCDEF", created_by="test")
    Team.objects.filter(pk=team.pk).update(sla_normal_hours=0)
    monkeypatch.setattr("core.services.timing_validation.validate_timing_snapshot",
                        lambda *args: pytest.fail("Unrelated settings must not scan teams"))
    settings.retention_days = 80
    settings.save()
    assert BotSettings.load().retention_days == 80


def test_unrelated_team_update_fields_allows_legacy_invalid_timing():
    team = Team.objects.create(trigger="old", internal_channel_id="C0123ABCDEF", created_by="test")
    Team.objects.filter(pk=team.pk).update(sla_normal_hours=0)
    team.refresh_from_db()
    team.is_active = False
    team.save(update_fields=["is_active"])
    team.refresh_from_db()
    assert not team.is_active
    assert team.sla_normal_hours == 0


def test_partial_timing_save_validates_only_the_values_actually_written():
    team = Team.objects.create(trigger="help", internal_channel_id="C0123ABCDEF", created_by="test")
    team.work_day_start = "23:00"  # A separate unsaved edit is not part of this update.
    team.sla_normal_hours = 1
    team.save(update_fields=["sla_normal_hours"])
    team.refresh_from_db()
    assert team.sla_normal_hours == 1
    assert team.work_day_start == ""


def test_existing_team_can_turn_off_legacy_unanswered_closing():
    team = Team.objects.create(trigger="help", internal_channel_id="C0123ABCDEF", created_by="test",
                               auto_close_unanswered=True)
    form = TeamForm({"trigger": team.trigger, "internal_channel_id": team.internal_channel_id,
                     "duty_tz": "UTC", "auto_close_unanswered": "False"}, instance=team)
    assert form.is_valid(), form.errors
    form.save()
    team.refresh_from_db()
    assert not team.auto_close_unanswered
