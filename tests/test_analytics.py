"""Stage 2: dashboard aggregation (team/member load), filters, and scoping."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.utils import timezone

from core.models import IntakePath, Request, RequestStatus, RequestUrgency, Team, TeamMembership
from core.services import analytics

pytestmark = pytest.mark.django_db


def _team(trigger):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_{trigger}", created_by="t"
    )


_TS = [0]


def _request(team, **kw):
    _TS[0] += 1
    ts = f"{_TS[0]}.1"
    defaults = dict(
        team=team,
        source_channel_id="C1",
        source_root_ts=ts,
        source_invocation_ts=ts,
        author_user_id="U_AUTHOR",
        question_text="вопрос",
        status=RequestStatus.OPEN,
        urgency=RequestUrgency.NORMAL,
    )
    defaults.update(kw)
    created_at = defaults.pop("created_at", None)
    req = Request.objects.create(**defaults)
    if created_at is not None:
        Request.objects.filter(pk=req.pk).update(created_at=created_at)
        req.refresh_from_db()
    return req


def test_resolve_period_defaults_last_30_days():
    d_from, d_to = analytics.resolve_period(None, None)
    assert (d_to - d_from).days == analytics.DEFAULT_PERIOD_DAYS


def test_resolve_period_explicit_and_swap():
    d_from, d_to = analytics.resolve_period("2026-01-10", "2026-01-01")
    # Swapped-order dates get normalized.
    assert d_from.isoformat() == "2026-01-01"
    assert d_to.isoformat() == "2026-01-10"


def test_resolve_period_clamps_unbounded_from_date():
    """`?from=0001-01-01` (or any absurdly old date) used to make
    `daily_activity()` loop over ~740k iterations (day by day) and produce
    a giant SVG on the dashboard — OOM/worker hang. Clamping `d_from` to
    `MAX_PERIOD_DAYS` before `d_to` guards against that without changing
    the behavior of normal (under-the-limit) periods.

    Evidence: core/services/analytics.py (resolve_period, MAX_PERIOD_DAYS).
    """
    d_from, d_to = analytics.resolve_period("0001-01-01", "2026-07-16")
    assert (d_to - d_from).days == analytics.MAX_PERIOD_DAYS
    assert d_from.isoformat() != "0001-01-01"


def test_resolve_period_within_max_is_not_clamped():
    """Symmetry: a period shorter than `MAX_PERIOD_DAYS` is left untouched by the clamp."""
    d_from, d_to = analytics.resolve_period("2026-06-01", "2026-07-01")
    assert d_from.isoformat() == "2026-06-01"
    assert d_to.isoformat() == "2026-07-01"


def test_filter_period_excludes_outside_range():
    t = _team("aa")
    now = timezone.now()
    inside = _request(t, created_at=now - timedelta(days=2))
    _request(t, created_at=now - timedelta(days=90))  # outside the period

    d_from, d_to = analytics.resolve_period(None, None)
    qs = analytics.filter_period(Request.objects.all(), d_from, d_to)
    assert list(qs.values_list("id", flat=True)) == [inside.id]


def test_team_load_counts_and_first_response():
    t = _team("aa")
    now = timezone.now()
    created = now - timedelta(seconds=600)
    # Answered on time (10-minute response).
    _request(
        t,
        status=RequestStatus.CLOSED,
        urgency=RequestUrgency.URGENT,
        created_at=created,
        answered_at=now,
        first_response_seconds=600,
        answered_by_user_id="U_RESP",
        sla_deadline=now + timedelta(hours=1),
    )
    # Open, no answer.
    _request(t, status=RequestStatus.OPEN, created_at=created)

    rows = analytics.team_load(Request.objects.all())
    assert len(rows) == 1
    row = rows[0]
    assert row["total"] == 2
    assert row["closed"] == 1
    assert row["open"] == 1
    assert row["urgent"] == 1
    assert row["normal"] == 1
    assert row["avg_frs"] == 600
    assert row["median_frs"] == 600


def test_team_load_sla_breach_and_compliance():
    t = _team("aa")
    now = timezone.now()
    created = now - timedelta(hours=5)
    # Breach: answered after the deadline.
    _request(
        t,
        status=RequestStatus.CLOSED,
        created_at=created,
        answered_at=now,
        sla_deadline=now - timedelta(hours=1),
    )
    # Within SLA: answered before the deadline.
    _request(
        t,
        status=RequestStatus.CLOSED,
        created_at=created,
        answered_at=now - timedelta(hours=2),
        sla_deadline=now,
    )

    rows = analytics.team_load(Request.objects.all())
    row = rows[0]
    assert row["sla_total"] == 2
    assert row["breached"] == 1
    assert row["sla_compliance_pct"] == 50.0


def test_summary_aggregates_whole_scope():
    t1, t2 = _team("aa"), _team("bb")
    _request(t1)
    _request(t2, status=RequestStatus.CLOSED)
    s = analytics.summary(Request.objects.all())
    assert s["total"] == 2
    assert s["closed"] == 1


def test_daily_activity_is_continuous_series():
    t = _team("aa")
    now = timezone.now()
    _request(t, created_at=now - timedelta(days=1))
    d_from, d_to = analytics.resolve_period(None, None)
    series = analytics.daily_activity(Request.objects.all(), d_from, d_to)
    # Continuous series: length = number of days inclusive.
    assert len(series) == (d_to - d_from).days + 1
    assert sum(r["created"] for r in series) == 1


def test_zone_breakdown_falls_back_to_request_type_for_path_level_requests():
    t = _team("aa")
    path = IntakePath.objects.create(team=t, name="Подборка ссылок")
    _request(t, intake_path=path)

    rows = analytics.zone_breakdown(Request.objects.all())

    assert rows[0]["zone__name"] == "Подборка ссылок"
    assert rows[0]["total"] == 1


def test_member_load_duty_and_answered_merge():
    t = _team("aa")
    now = timezone.now()
    created = now - timedelta(seconds=300)
    # U1 was on duty and answered.
    _request(
        t,
        duty_user_id="U1",
        answered_by_user_id="U1",
        status=RequestStatus.CLOSED,
        created_at=created,
        answered_at=now,
        first_response_seconds=300,
    )
    # U2 was only on duty.
    _request(t, duty_user_id="U2", created_at=created)

    rows = analytics.member_load(Request.objects.all())
    by_id = {r["user_id"]: r for r in rows}
    assert by_id["U1"]["duty_count"] == 1
    assert by_id["U1"]["answered_count"] == 1
    assert by_id["U1"]["avg_frs"] == 300
    assert by_id["U2"]["duty_count"] == 1
    assert by_id["U2"]["answered_count"] == 0
    # Team distribution is present.
    assert "aa" in by_id["U1"]["teams_label"]


def test_member_load_team_distribution_across_teams():
    t1, t2 = _team("aa"), _team("bb")
    _request(t1, answered_by_user_id="U1")
    _request(t2, answered_by_user_id="U1")
    rows = analytics.member_load(Request.objects.all())
    u1 = next(r for r in rows if r["user_id"] == "U1")
    assert "aa×1" in u1["teams_label"]
    assert "bb×1" in u1["teams_label"]


def test_scoped_request_qs_superuser_sees_all():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    t1, t2 = _team("aa"), _team("bb")
    _request(t1)
    _request(t2)
    assert analytics.scoped_request_qs(su).count() == 2


def test_scoped_request_qs_member_sees_only_own_team():
    u = User.objects.create_user("u1", password="x", is_staff=True)
    t1, t2 = _team("aa"), _team("bb")
    TeamMembership.objects.create(user=u, team=t1)
    _request(t1)
    _request(t2)

    qs = analytics.scoped_request_qs(u)
    assert qs.count() == 1
    assert qs.first().team_id == t1.id
    # And the teams in scope are only their own.
    assert list(analytics.scoped_teams(u)) == [t1]


def test_scoped_teams_superuser_sees_all():
    su = User.objects.create_superuser("su2", "su2@example.org", "x")
    t1, t2 = _team("aa"), _team("bb")
    assert set(analytics.scoped_teams(su)) == {t1, t2}
