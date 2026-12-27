"""Report overdue work only for requests that still need a response."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone
from freezegun import freeze_time

from core.models import Request, RequestStatus, RequestUrgency, Team
from core.services.ops_notify import collect_health_issues

pytestmark = pytest.mark.django_db


def _team(**kw):
    defaults = dict(
        trigger="stuck",
        internal_channel_id="C_INT",
        created_by="t",
        duty_tz="Asia/Bangkok",  # UTC+7 — the workspace this was reported from
    )
    defaults.update(kw)
    return Team.objects.create(**defaults)


def _overdue_request(team):
    return Request.objects.create(
        team=team,
        source_channel_id=f"CSRC{team.pk}",
        source_root_ts="200.2",
        source_invocation_ts="200.2",
        internal_thread_ts="300.3",
        author_user_id="U_AUTH",
        question_text="q",
        status=RequestStatus.OPEN,
        urgency=RequestUrgency.NORMAL,
        sla_deadline=timezone.now() - timedelta(hours=6),
        sla_breach_notified_at=None,
    )


def _stuck_issue():
    return next(
        (i for i in collect_health_issues() if i.key == "sla_tick_stuck"), None
    )


_AFTER_HOURS_FOR_THE_TEAM = "2026-08-13 14:05:00"
# 06:05 UTC is 13:05 for the team — working hours on both clocks.
_WORKING_FOR_THE_TEAM = "2026-08-13 06:05:00"


def test_no_alert_while_the_team_is_off_the_clock():
    team = _team()
    with freeze_time(_AFTER_HOURS_FOR_THE_TEAM, tz_offset=0):
        _overdue_request(team)
        assert _stuck_issue() is None


def test_alert_during_the_team_working_hours():
    """The detector must still catch a genuinely stuck request."""
    team = _team()
    with freeze_time(_WORKING_FOR_THE_TEAM, tz_offset=0):
        _overdue_request(team)
        issue = _stuck_issue()
        assert issue is not None
        assert issue.count == 1


def test_alert_names_the_requests_so_it_can_be_acted_on():
    """A bare count is not actionable: the duty person cannot tell a real
    stuck request from the daily false positive, and cannot open it."""
    team = _team()
    with freeze_time(_WORKING_FOR_THE_TEAM, tz_offset=0):
        req = _overdue_request(team)
        issue = _stuck_issue()
        assert issue is not None
        assert f"#{req.id}" in issue.message
        assert team.trigger in issue.message


def test_a_second_team_still_on_the_clock_is_counted():
    """Teams are evaluated independently — one team's evening must not hide
    another team's genuinely stuck request."""
    off_hours_team = _team()
    on_hours_team = _team(trigger="utc", internal_channel_id="C_INT2", duty_tz="UTC")

    with freeze_time(_AFTER_HOURS_FOR_THE_TEAM, tz_offset=0):
        _overdue_request(off_hours_team)
        counted = _overdue_request(on_hours_team)

        issue = _stuck_issue()
        assert issue is not None
        assert issue.count == 1
        assert f"#{counted.id}" in issue.message
