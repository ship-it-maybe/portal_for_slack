from datetime import UTC, datetime

import pytest
from django.utils import timezone
from freezegun import freeze_time


pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("solution_mode", [False, True])
@pytest.mark.parametrize("override", [None, 0, 48])
def test_team_example_matches_auto_close_tick(monkeypatch, language, solution_mode, override):
    """The settings preview must match real closure eligibility, including zero and inheritance."""
    from datetime import timedelta
    from unittest.mock import MagicMock
    from zoneinfo import ZoneInfo

    from django.utils.translation import override as language_override

    from core.models import Request, RequestStatus
    from core.tasks import auto_close_tick
    from core.team_management import team_timing_example

    _set_global(auto_close_hours=48, auto_close_clarify_hours=24)
    team = _make_team(
        duty_tz="Europe/Moscow", resolution_workflow=solution_mode,
        work_day_start="08:00", work_day_end="17:00", skip_weekends=True,
        sla_normal_hours=72, sla_urgent_hours=4, auto_close_hours=override,
        auto_close_unanswered=True,
    )
    start = datetime(2026, 12, 14, 8, tzinfo=ZoneInfo("Europe/Moscow"))
    with language_override(language):
        example = team_timing_example(team, start)
    assert example["deadline"] == datetime(2026, 12, 23, 17, tzinfo=start.tzinfo)
    assert team_timing_example(team, start, "urgent")["deadline"] == start + timedelta(hours=4)
    hours = 48 if override is None else override
    threshold = start + timedelta(hours=hours)
    assert example["archive_threshold"] == threshold
    assert example["close_threshold"] == (None if solution_mode else threshold)
    assert example["clarify_threshold"] == (None if solution_mode else start + timedelta(hours=24))
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    requests = []
    for index, status in enumerate([RequestStatus.OPEN, RequestStatus.RESOLVED] if solution_mode
                                   else [RequestStatus.OPEN, RequestStatus.ANSWERED]):
        req = Request.objects.create(
            team=team, status=status, resolution_workflow=solution_mode,
            source_channel_id="C1", source_root_ts=str(index), source_invocation_ts=str(index),
            author_user_id="U1", resolved_at=start if status == RequestStatus.RESOLVED else None,
            internal_thread_ts=f"200.{index}",
        )
        Request.objects.filter(pk=req.pk).update(created_at=start, last_activity_at=start)
        requests.append(req)
    with freeze_time(threshold - timedelta(seconds=1)):
        auto_close_tick()
    for req in requests:
        req.refresh_from_db()
        assert req.status != RequestStatus.CLOSED
    with freeze_time(threshold):
        auto_close_tick()
    for req in requests:
        req.refresh_from_db()
        expected = RequestStatus.OPEN if solution_mode and req == requests[0] else RequestStatus.CLOSED
        assert req.status == expected


@pytest.mark.parametrize("hours", [0, 24])
def test_team_example_clarification_threshold_matches_tick(monkeypatch, hours):
    """Clarification uses its own inactivity threshold, not the ordinary answer timer."""
    from datetime import timedelta
    from unittest.mock import MagicMock

    from core.models import Request, RequestStatus
    from core.tasks import auto_close_tick
    from core.team_management import team_timing_example

    team = _make_team(auto_close_hours=48, auto_close_clarify_hours=hours, sla_normal_hours=4)
    start = datetime(2026, 12, 14, 8, tzinfo=UTC)
    example = team_timing_example(team, start)
    req = Request.objects.create(
        team=team, source_channel_id="C1", source_root_ts="clarify", source_invocation_ts="1",
        author_user_id="U1", last_clarify_at=start,
        internal_thread_ts="200.1",
    )
    Request.objects.filter(pk=req.pk).update(created_at=start, last_activity_at=start)
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    with freeze_time(example["clarify_threshold"] - timedelta(seconds=1)):
        auto_close_tick()
    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN
    with freeze_time(example["clarify_threshold"]):
        auto_close_tick()
    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED


def test_team_example_elapsed_threshold_crosses_dst():
    """Closing counts elapsed hours even when a team's clocks change."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from core.team_management import team_timing_example

    team = _make_team(duty_tz="Europe/Berlin", auto_close_hours=48, sla_normal_hours=4, auto_close_unanswered=True)
    start = datetime(2026, 3, 28, 8, tzinfo=ZoneInfo("Europe/Berlin"))
    example = team_timing_example(team, start)
    assert example["close_threshold"].astimezone(UTC) - start.astimezone(UTC) == timedelta(hours=48)


def _set_global(**kw):
    """Set global BotSettings singleton values and invalidate the cache."""
    from core.models import BotSettings

    bs = BotSettings.load()
    for k, v in kw.items():
        setattr(bs, k, v)
    bs.save()  # post_save calls bump_version() and clears the cache.
    return bs


def _make_team(**kw):
    from core.models import Team

    defaults = dict(
        trigger="wh",
        internal_channel_id="C_WH",
        created_by="test",
        duty_tz="UTC",
    )
    defaults.update(kw)
    return Team.objects.create(**defaults)


def _set_legacy_global(**values):
    """Reproduce invalid historical data without bypassing the new save contract."""
    from core.models import BotSettings
    from core.services.settings_resolver import bump_version

    BotSettings.objects.filter(pk=1).update(**values)
    bump_version()


def test_urgent_skips_weekend_hours():
    """Urgent SLA counts working hours and excludes weekends."""
    _set_global(
        sla_urgent_hours=4, work_day_start="10:00", work_day_end="19:00",
        skip_weekends=True,
    )

    # Friday 22:00 UTC is outside the window; four work hours end Monday at 14:00.
    with freeze_time("2026-04-24 22:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("urgent")
    assert deadline == datetime(2026, 4, 27, 14, 0, tzinfo=UTC)


def test_urgent_friday_evening_lands_in_work_hours():
    """A Friday-evening deadline lands in Monday work hours, not at 04:00."""
    _set_global(
        sla_urgent_hours=4, work_day_start="10:00", work_day_end="19:00",
        skip_weekends=True,
    )

    # Friday 18:00 UTC leaves one hour today and three hours on Monday.
    with freeze_time("2026-04-24 18:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("urgent")
    assert deadline == datetime(2026, 4, 27, 13, 0, tzinfo=UTC)
    assert deadline.hour >= 10


def test_urgent_adds_real_hours():
    _set_global(
        sla_urgent_hours=4, work_day_start="10:00", work_day_end="19:00",
    )

    with freeze_time("2026-04-20 11:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("urgent")
    assert deadline == datetime(2026, 4, 20, 15, 0, tzinfo=UTC)


def test_normal_respects_work_hours():
    _set_global(
        sla_normal_hours=4, work_day_start="10:00", work_day_end="19:00",
        skip_weekends=True,
    )

    with freeze_time("2026-04-20 17:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("normal")
    # Count two hours today and two tomorrow; team=None keeps all times in UTC.
    assert deadline == datetime(2026, 4, 21, 12, 0, tzinfo=UTC)


def test_normal_skips_weekend():
    _set_global(
        sla_normal_hours=1, work_day_start="10:00", work_day_end="19:00",
        skip_weekends=True,
    )

    # 2026-04-25 is a Saturday.
    with freeze_time("2026-04-25 11:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("normal")
    assert deadline == datetime(2026, 4, 27, 11, 0, tzinfo=UTC)


def test_normal_uses_team_timezone():
    """Interpret the work window in the team timezone rather than UTC."""
    _set_global(
        sla_normal_hours=1, work_day_start="10:00", work_day_end="19:00",
        skip_weekends=True,
    )
    team = _make_team(duty_tz="Europe/Moscow")

    # Monday 06:00 UTC is 09:00 MSK, before the workday starts.
    # Wait until 10:00 MSK, then add one hour to reach 11:00 MSK or 08:00 UTC.
    with freeze_time("2026-04-20 06:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("normal", team=team)

    assert deadline == datetime(2026, 4, 20, 8, 0, tzinfo=UTC)
    # A mistaken UTC-based calculation would instead produce 11:00 UTC.
    assert deadline != datetime(2026, 4, 20, 11, 0, tzinfo=UTC)


def test_per_team_sla_override():
    """A per-team SLA-hours override takes precedence over the global value."""
    _set_global(sla_urgent_hours=4)
    team = _make_team(sla_urgent_hours=2)

    with freeze_time("2026-04-20 11:00:00", tz_offset=0):
        from core.services.working_hours import compute_sla_deadline

        deadline = compute_sla_deadline("urgent", team=team)
    assert deadline == datetime(2026, 4, 20, 13, 0, tzinfo=UTC)


def test_add_working_hours_guard_start_after_end():
    """An invalid work window raises ValueError instead of looping forever."""
    _set_legacy_global(work_day_start="19:00", work_day_end="10:00")

    from core.services.working_hours import add_working_hours
    from django.utils import timezone

    with pytest.raises(ValueError):
        add_working_hours(timezone.now(), 4)


def test_add_working_hours_guard_equal_window():
    _set_legacy_global(work_day_start="10:00", work_day_end="10:00")

    from core.services.working_hours import add_working_hours
    from django.utils import timezone

    with pytest.raises(ValueError):
        add_working_hours(timezone.now(), 1)


def test_add_working_hours_guard_nonpositive_hours():
    """A nonpositive SLA raises ValueError instead of deadline=now, which would
    immediately and falsely breach every request."""
    from core.services.working_hours import add_working_hours

    with pytest.raises(ValueError):
        add_working_hours(timezone.now(), 0)
    with pytest.raises(ValueError):
        add_working_hours(timezone.now(), -5)


def test_compute_sla_deadline_nonpositive_propagates():
    """A zero-hour SLA setting propagates ValueError from compute_sla_deadline.
    create_request catches (ValueError, RuntimeError) and leaves sla_deadline=None,
    so configuration errors do not become immediate breaches."""
    _set_legacy_global(sla_normal_hours=0)

    from core.services.working_hours import compute_sla_deadline

    with pytest.raises(ValueError):
        compute_sla_deadline("normal", now=timezone.now())


def test_is_working_time_weekend():
    _set_global(work_day_start="10:00", work_day_end="19:00", skip_weekends=True)

    from core.services.working_hours import is_working_time

    with freeze_time("2026-04-25 12:00:00", tz_offset=0):
        assert is_working_time(timezone.now()) is False


def test_is_sla_breach_effective_normal_weekend():
    _set_global(work_day_start="10:00", work_day_end="19:00", skip_weekends=True)

    from core.services.working_hours import is_sla_breach_effective

    with freeze_time("2026-04-25 12:00:00", tz_offset=0):
        assert is_sla_breach_effective("normal") is False
        assert is_sla_breach_effective("urgent") is False
