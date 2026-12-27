"""Temporal correctness — HH:MM validation and the SLA matrix (freezegun)."""

from datetime import UTC, datetime, time

import pytest
from django.core.exceptions import ValidationError
from freezegun import freeze_time

from core.models import BotSettings, Team
from core.services.hhmm import normalize_hhmm, parse_hhmm

pytestmark = pytest.mark.django_db


def _set_global(**kw):
    bs = BotSettings.load()
    for k, v in kw.items():
        setattr(bs, k, v)
    bs.save()
    return bs


def _team(**kw):
    defaults = dict(trigger="tm", internal_channel_id="C_TM", created_by="t", duty_tz="UTC")
    defaults.update(kw)
    return Team.objects.create(**defaults)


def test_parse_accepts_single_digit_hour():
    assert parse_hhmm("9:00") == time(9, 0)
    assert normalize_hhmm("9:00") == "09:00"


@pytest.mark.parametrize("bad", ["25:00", "10:61", "abc", "1000", "", "10:"])
def test_parse_rejects_invalid(bad):
    with pytest.raises(ValueError):
        parse_hhmm(bad)


def test_botsettings_clean_rejects_start_after_end_as_time():
    # A string comparison "10:00" >= "9:00" would give False (a bug); as TIME it's True.
    bs = BotSettings.load()
    bs.work_day_start = "10:00"
    bs.work_day_end = "9:00"
    with pytest.raises(ValidationError):
        bs.full_clean()


def test_botsettings_clean_accepts_and_normalizes():
    bs = BotSettings.load()
    bs.work_day_start = "9:00"
    bs.work_day_end = "18:00"
    bs.full_clean()
    assert bs.work_day_start == "09:00"


def test_team_partial_override_effective_window_rejected():
    # team sets only start=20:00, inherits global end=19:00 → 20:00>=19:00.
    _set_global(work_day_start="10:00", work_day_end="19:00")
    team = Team(trigger="tm", internal_channel_id="C_TM", created_by="t",
                work_day_start="20:00", work_day_end="")
    with pytest.raises(ValidationError):
        team.full_clean()


def test_urgent_skips_weekend_when_created_on_saturday():
    _set_global(
        sla_urgent_hours=4, work_day_start="10:00", work_day_end="19:00",
        skip_weekends=True,
    )
    # 2026-04-25 is a Saturday: hours don't tick on weekends → Monday 14:00.
    with freeze_time("2026-04-25 11:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("urgent")
    assert deadline == datetime(2026, 4, 27, 14, 0, tzinfo=UTC)


def test_urgent_respects_work_hours_on_weekend():
    """With skip_weekends=False, the urgent SLA counts hours within the window on Saturday too."""
    _set_global(
        sla_urgent_hours=4, work_day_start="10:00", work_day_end="19:00",
        skip_weekends=False,
    )
    with freeze_time("2026-04-25 11:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("urgent")
    assert deadline == datetime(2026, 4, 25, 15, 0, tzinfo=UTC)


def test_normal_friday_rolls_to_monday():
    _set_global(sla_normal_hours=4, work_day_start="10:00", work_day_end="19:00", skip_weekends=True)
    # Friday 2026-04-24 18:00 UTC: 1h today (until 19), 3h Monday 10-13.
    with freeze_time("2026-04-24 18:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("normal")
    assert deadline == datetime(2026, 4, 27, 13, 0, tzinfo=UTC)


def test_normal_crosses_month_boundary():
    _set_global(sla_normal_hours=4, work_day_start="10:00", work_day_end="19:00", skip_weekends=True)
    # Friday 2026-05-29 18:00: 1h today, 3h Monday 2026-06-01 10-13.
    with freeze_time("2026-05-29 18:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("normal")
    assert deadline == datetime(2026, 6, 1, 13, 0, tzinfo=UTC)


def test_normal_in_team_timezone():
    _set_global(sla_normal_hours=1, work_day_start="10:00", work_day_end="19:00", skip_weekends=True)
    team = _team(duty_tz="Europe/Moscow")
    # 06:00 UTC = 09:00 MSK (before start); wait until 10:00 MSK, +1h = 11:00 MSK = 08:00 UTC.
    with freeze_time("2026-04-20 06:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("normal", team=team)
    assert deadline == datetime(2026, 4, 20, 8, 0, tzinfo=UTC)
