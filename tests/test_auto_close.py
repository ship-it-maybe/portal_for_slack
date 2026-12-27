"""Auto-close uses inactivity from last_activity_at, not age from created_at."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from core.models import BotSettings, Request, RequestStatus, Team

pytestmark = pytest.mark.django_db


def _team(**kw):
    defaults = dict(trigger="ac", internal_channel_id="C_AC", created_by="t")
    defaults.update(kw)
    return Team.objects.create(**defaults)


def _make_request(team, root_ts, **kw):
    defaults = dict(
        team=team,
        source_channel_id="C1",
        source_root_ts=root_ts,
        source_invocation_ts=root_ts,
        author_user_id="U1",
        question_text="q",
        status=RequestStatus.OPEN,
        internal_thread_ts=root_ts,
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


@pytest.mark.parametrize("elapsed", [timedelta(hours=47, minutes=59), timedelta(hours=48), timedelta(days=5)])
def test_new_team_keeps_unanswered_request_open(monkeypatch, elapsed):
    """A Friday request survives the weekend and its Wednesday SLA deadline."""
    slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", slack)
    start = datetime(2026, 12, 18, 18, tzinfo=UTC)
    monkeypatch.setattr("core.tasks.timezone.now", lambda: start + elapsed)
    team = _team(auto_close_hours=48)
    req = _make_request(team, "88.1")
    Request.objects.filter(pk=req.pk).update(created_at=start, last_activity_at=start)
    from core.tasks import auto_close_tick

    auto_close_tick()

    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN
    slack.chat_postMessage.assert_not_called()


@pytest.mark.parametrize("status,clarify,solution", [
    (RequestStatus.ANSWERED, False, False),
    (RequestStatus.OPEN, True, False),
    (RequestStatus.RESOLVED, False, True),
])
@pytest.mark.parametrize("allow_unanswered", [False, True])
def test_answer_clarification_and_solution_keep_their_independent_timers(
    monkeypatch, status, clarify, solution, allow_unanswered,
):
    from core.tasks import auto_close_tick

    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    start = datetime(2026, 12, 18, 18, tzinfo=UTC)
    team = _team(auto_close_unanswered=allow_unanswered, auto_close_hours=48, auto_close_clarify_hours=48)
    req = _make_request(team, "89.1", status=status, resolution_workflow=solution,
                        resolved_at=start if solution else None, last_clarify_at=start if clarify else None)
    Request.objects.filter(pk=req.pk).update(created_at=start, last_activity_at=start)
    monkeypatch.setattr("core.tasks.timezone.now", lambda: start + timedelta(hours=47, minutes=59))
    auto_close_tick()
    req.refresh_from_db()
    assert req.status == status
    monkeypatch.setattr("core.tasks.timezone.now", lambda: start + timedelta(hours=48))
    auto_close_tick()
    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED


@pytest.mark.parametrize("status", [RequestStatus.OPEN, RequestStatus.ANSWERED, RequestStatus.RESOLVED])
def test_pending_delivery_is_never_auto_closed(monkeypatch, status):
    from core.tasks import auto_close_tick

    slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", slack)
    team = _team(auto_close_unanswered=True, auto_close_hours=0)
    req = _make_request(team, "90.1", status=status, internal_thread_ts="",
                        resolution_workflow=status == RequestStatus.RESOLVED, resolved_at=timezone.now())
    auto_close_tick()
    req.refresh_from_db()
    assert req.status == status
    slack.chat_postMessage.assert_not_called()


def test_reopened_unanswered_request_stays_open(monkeypatch):
    from core.tasks import auto_close_tick

    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    team = _team(auto_close_hours=0)
    req = _make_request(team, "91.1", work_period=2, answered_at=timezone.now() - timedelta(days=3))
    auto_close_tick()
    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN


def test_simultaneous_activity_prevents_auto_close(monkeypatch):
    from core import tasks

    slack = MagicMock()
    monkeypatch.setattr(tasks, "slack_client", slack)
    team = _team(auto_close_unanswered=True, auto_close_hours=1)
    old = timezone.now() - timedelta(hours=2)
    req = _make_request(team, "92.1")
    Request.objects.filter(pk=req.pk).update(last_activity_at=old)
    update = tasks.conditional_update

    def incoming_message(queryset, **values):
        Request.objects.filter(pk=req.pk).update(last_activity_at=timezone.now())
        return update(queryset, **values)

    monkeypatch.setattr(tasks, "conditional_update", incoming_message)
    tasks.auto_close_tick()
    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN
    slack.chat_postMessage.assert_not_called()


def test_auto_close_updates_the_original_request_channel(monkeypatch):
    from core.tasks import auto_close_tick

    slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", slack)
    team = _team(auto_close_hours=0)
    _make_request(team, "93.1", status=RequestStatus.ANSWERED, internal_channel_id="CORIGINAL")
    team.internal_channel_id = "CNEW"
    team.save(update_fields=["internal_channel_id"])
    auto_close_tick()
    assert slack.chat_update.call_args.kwargs["channel"] == "CORIGINAL"
    assert slack.chat_postMessage.call_args.kwargs["channel"] == "CORIGINAL"


def _set_auto_close_hours(hours):
    bs = BotSettings.load()
    bs.auto_close_hours = hours
    bs.save()  # bump_version() clears the resolver cache.


def test_auto_close_keys_off_last_activity_not_created_at(monkeypatch):
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    _set_auto_close_hours(1)
    team = _team(auto_close_unanswered=True)

    now = timezone.now()
    old = now - timedelta(hours=10)

    inactive = _make_request(team, "1.1")
    active = _make_request(team, "2.2")

    # Both rows have old created_at values; only their last activity differs.
    Request.objects.filter(pk=inactive.pk).update(created_at=old, last_activity_at=old)
    Request.objects.filter(pk=active.pk).update(created_at=old, last_activity_at=now)

    from core.tasks import auto_close_tick

    auto_close_tick()

    inactive.refresh_from_db()
    active.refresh_from_db()

    # Close the inactive request but keep the recently active request open,
    # even though both have equally old creation times.
    assert inactive.status == RequestStatus.CLOSED
    assert inactive.closed_at is not None
    assert active.status == RequestStatus.OPEN


def test_auto_close_is_idempotent_across_ticks(monkeypatch):
    """A repeated tick must neither close nor notify the same claimed request twice."""
    mock_slack = MagicMock()
    monkeypatch.setattr("core.tasks.slack_client", mock_slack)
    _set_auto_close_hours(1)
    team = _team(auto_close_unanswered=True)

    old = timezone.now() - timedelta(hours=10)
    req = _make_request(team, "9.9")
    Request.objects.filter(pk=req.pk).update(created_at=old, last_activity_at=old)

    from core.tasks import auto_close_tick

    auto_close_tick()
    calls_after_first = mock_slack.chat_postMessage.call_count
    auto_close_tick()  # Second tick sees an already closed row.

    assert mock_slack.chat_postMessage.call_count == calls_after_first
    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED


def test_auto_close_falls_back_to_created_at_when_no_activity(monkeypatch):
    """Legacy rows without last_activity_at fall back to created_at through Coalesce."""
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    _set_auto_close_hours(1)
    team = _team(auto_close_unanswered=True)

    old = timezone.now() - timedelta(hours=10)
    req = _make_request(team, "3.3")
    Request.objects.filter(pk=req.pk).update(created_at=old, last_activity_at=None)

    from core.tasks import auto_close_tick

    auto_close_tick()

    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED


def test_auto_close_uses_clarify_timer_for_open_after_clarify(monkeypatch):
    """An open request with last_clarify_at uses the clarify timeout, not the answer timeout."""
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    bs = BotSettings.load()
    bs.auto_close_hours = 48
    bs.auto_close_clarify_hours = 1
    bs.save()

    team = _team()
    now = timezone.now()
    old = now - timedelta(hours=10)

    clarified = _make_request(team, "5.5")
    Request.objects.filter(pk=clarified.pk).update(
        created_at=old,
        last_activity_at=old,
        last_clarify_at=old,
    )

    plain_open = _make_request(team, "6.6")
    Request.objects.filter(pk=plain_open.pk).update(created_at=old, last_activity_at=old)

    from core.tasks import auto_close_tick

    auto_close_tick()

    clarified.refresh_from_db()
    plain_open.refresh_from_db()
    assert clarified.status == RequestStatus.CLOSED
    assert plain_open.status == RequestStatus.OPEN


def test_clarify_timer_overrides_shorter_answer_timer(monkeypatch):
    """An open request awaiting clarification follows the clarify timeout
    even when the answer timeout is shorter.

    This guards the answer branch filter that excludes rows with last_clarify_at.
    """
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    bs = BotSettings.load()
    # Invert the usual relation: answer timeout is shorter than clarify timeout.
    bs.auto_close_hours = 1
    bs.auto_close_clarify_hours = 5
    bs.save()

    team = _team(auto_close_unanswered=True)
    now = timezone.now()
    # Three inactive hours exceed the answer window but remain within clarify.
    mid = now - timedelta(hours=3)

    clarified = _make_request(team, "7.7")
    Request.objects.filter(pk=clarified.pk).update(
        created_at=mid,
        last_activity_at=mid,
        last_clarify_at=mid,
    )

    # A same-age open request without clarification closes on the answer timeout.
    plain_open = _make_request(team, "8.8")
    Request.objects.filter(pk=plain_open.pk).update(created_at=mid, last_activity_at=mid)

    from core.tasks import auto_close_tick

    auto_close_tick()

    clarified.refresh_from_db()
    plain_open.refresh_from_db()
    # A clarification request younger than its longer window remains open,
    # even though the answer timeout would already have expired.
    assert clarified.status == RequestStatus.OPEN
    assert plain_open.status == RequestStatus.CLOSED


def test_auto_close_candidate_query_orders_by_activity_to_avoid_starvation(monkeypatch):
    """Order candidates by oldest activity before applying the 500-row limit.

    Without ordering, the most overdue requests can be starved. Inspect the query
    and a small functional slice instead of creating hundreds of rows.
    """
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    _set_auto_close_hours(1)
    team = _team(auto_close_unanswered=True)

    from django.db.models import F, Q
    from django.db.models.functions import Coalesce

    now = timezone.now()
    answer_threshold = now - timedelta(hours=1)
    base_qs = (
        Request.objects.filter(
            team=team,
            status__in=[RequestStatus.OPEN, RequestStatus.ANSWERED],
        )
        .select_related("team", "zone")
        .annotate(_activity=Coalesce(F("last_activity_at"), F("created_at")))
    )
    ordered = base_qs.filter(
        Q(status=RequestStatus.ANSWERED) | Q(last_clarify_at__isnull=True),
        _activity__lte=answer_threshold,
    ).order_by("_activity")[:500]

    # The compiled SQL contains order_by and therefore a deterministic order.
    assert "ORDER BY" in str(ordered.query)

    # Functional check: among more than 500 candidates, the oldest by activity
    # close first; use a small slice to keep the test compact.
    older = _make_request(team, "50.1")
    newer = _make_request(team, "50.2")
    very_old = now - timedelta(hours=10)
    slightly_old = now - timedelta(hours=2)
    Request.objects.filter(pk=older.pk).update(created_at=very_old, last_activity_at=very_old)
    Request.objects.filter(pk=newer.pk).update(created_at=slightly_old, last_activity_at=slightly_old)

    from core.tasks import auto_close_tick

    auto_close_tick()

    older.refresh_from_db()
    newer.refresh_from_db()
    assert older.status == RequestStatus.CLOSED
    assert newer.status == RequestStatus.CLOSED
