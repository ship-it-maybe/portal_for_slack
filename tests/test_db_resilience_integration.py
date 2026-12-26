"""The retry helper (`core.db_resilience.retriable_db`/`retry_on_db_blip`),
applied to real hot-path reads and claim-then-act writes in the
create flow/answer flow/duty resolver/intake.

We isolate `connection.close()` with a mock object (same technique as
tests/test_health.py) so we don't tear down the test's real connection
inside pytest-django's transactional wrapping; the blip itself is simulated
at the ORM-call level (`Manager.filter`/`Manager.create`), to verify the
end-to-end behavior of the specific function, not just the helper itself
(already covered by tests/test_db_resilience.py).

Evidence: resilience to a managed-PG flap — retry on hot READS (resolving
team/zone/duty roster in the bolt create flow and answer) and protected
WRITES (Request.create, MirrorEvent reserve, IntakeOutcomeLog).
"""

from __future__ import annotations

from unittest import mock

import pytest
from django.db import OperationalError
from django.utils import timezone

from bolt.handlers import answer, create_request
from core.models import (
    DutyMember,
    DutyRosterEntry,
    Request,
    RequestStatus,
    Team,
    Zone,
)
from core.services.duty.roster import get_roster_duty

pytestmark = pytest.mark.django_db


def _team(trigger="dbr"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )


def _request(team, **kw):
    defaults = dict(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        author_name="Тест Автор",
        question_text="вопрос",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def _patch_fake_connection(monkeypatch) -> mock.Mock:
    """Replaces `connection` in db_resilience with a mock object — the
    test's real connection isn't closed (otherwise we'd tear down
    pytest-django's transactional wrapping), but we can observe the `.close()` call."""
    import core.db_resilience as db_resilience

    fake_conn = mock.Mock()
    monkeypatch.setattr(db_resilience, "connection", fake_conn)
    return fake_conn


def _flaky_once(real_callable, calls: dict, exc: Exception):
    """Wrapper: the first call raises `exc`, the rest delegate to the real call."""

    def _wrapped(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise exc
        return real_callable(*args, **kwargs)

    return _wrapped


def test_get_team_retries_on_db_blip(monkeypatch):
    fake_conn = _patch_fake_connection(monkeypatch)
    team = _team("t1")
    calls = {"n": 0}
    monkeypatch.setattr(
        Team.objects,
        "filter",
        _flaky_once(
            Team.objects.filter, calls, OperationalError("SSL SYSCALL error: EOF detected")
        ),
    )

    result = create_request._get_team(team.id)

    assert result is not None and result.id == team.id
    assert calls["n"] == 2
    assert fake_conn.close.call_count == 1


def test_get_team_raises_after_sustained_failure(monkeypatch):
    fake_conn = _patch_fake_connection(monkeypatch)
    team = _team("t2")
    monkeypatch.setattr(
        Team.objects,
        "filter",
        mock.Mock(side_effect=OperationalError("server closed the connection unexpectedly")),
    )

    with pytest.raises(OperationalError):
        create_request._get_team(team.id)

    assert fake_conn.close.call_count == 3  # DEFAULT_ATTEMPTS


def test_get_zone_retries_on_db_blip(monkeypatch):
    fake_conn = _patch_fake_connection(monkeypatch)
    team = _team("t3")
    zone = Zone.objects.create(team=team, name="Общий", is_active=True)
    calls = {"n": 0}
    monkeypatch.setattr(
        Zone.objects,
        "filter",
        _flaky_once(Zone.objects.filter, calls, OperationalError("SSL SYSCALL error: EOF detected")),
    )

    result = create_request._get_zone(zone.id, team)

    assert result is not None and result.id == zone.id
    assert calls["n"] == 2
    assert fake_conn.close.call_count == 1


def test_answer_get_request_retries_on_db_blip(monkeypatch):
    fake_conn = _patch_fake_connection(monkeypatch)
    team = _team("t4")
    req = _request(team)
    calls = {"n": 0}
    monkeypatch.setattr(
        Request.objects,
        "select_related",
        _flaky_once(
            Request.objects.select_related,
            calls,
            OperationalError("SSL SYSCALL error: EOF detected"),
        ),
    )

    result = answer._get_request(req.id)

    assert result is not None and result.id == req.id
    assert calls["n"] == 2
    assert fake_conn.close.call_count == 1


def test_get_roster_duty_retries_on_db_blip(monkeypatch):
    fake_conn = _patch_fake_connection(monkeypatch)
    team = _team("t5")
    member = DutyMember.objects.create(
        team=team, slack_user_id="U_DUTY", display_name="Дежурный", is_active=True
    )
    DutyRosterEntry.objects.create(
        team=team, date=timezone.localdate(), role="default", member=member
    )
    calls = {"n": 0}
    monkeypatch.setattr(
        DutyRosterEntry.objects,
        "filter",
        _flaky_once(
            DutyRosterEntry.objects.filter,
            calls,
            OperationalError("SSL SYSCALL error: EOF detected"),
        ),
    )

    result = get_roster_duty(team)

    assert result == "U_DUTY"
    assert calls["n"] == 2
    assert fake_conn.close.call_count == 1


def test_get_roster_duty_raises_after_sustained_failure(monkeypatch):
    """A persistent failure (not a single blip) propagates — the calling
    code (`_resolve_duty_best_effort`) already catches any exceptions
    (fail-open, fallback to GCal), but the resolver itself must not silently
    swallow the failure."""
    fake_conn = _patch_fake_connection(monkeypatch)
    team = _team("t6")
    monkeypatch.setattr(
        DutyRosterEntry.objects,
        "filter",
        mock.Mock(side_effect=OperationalError("server closed the connection unexpectedly")),
    )

    with pytest.raises(OperationalError):
        get_roster_duty(team)

    assert fake_conn.close.call_count == 3


def _payload(**kw):
    defaults = dict(
        channel="C_SRC", thread_ts="100.0", invocation_ts="100.0", author="U_AUTH",
    )
    defaults.update(kw)
    return defaults


def test_create_request_row_retries_on_db_blip(monkeypatch):
    from core.services.slack_profile import SlackAuthorProfile

    fake_conn = _patch_fake_connection(monkeypatch)
    team = _team("t7")
    calls = {"n": 0}
    real_create = Request.objects.create

    def flaky_create(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("SSL SYSCALL error: EOF detected")
        return real_create(*args, **kwargs)

    monkeypatch.setattr(Request.objects, "create", flaky_create)

    req = create_request._create_request_row(
        team=team,
        zone=None,
        intake_path=None,
        payload=_payload(),
        urgency="normal",
        author_profile=SlackAuthorProfile(name="Автор", department=""),
        duty_user_id=None,
        duty_user_name="",
        question_text="вопрос",
        sla_deadline=None,
        routed_calendar=None,
    )

    assert Request.objects.filter(pk=req.id).exists()
    assert Request.objects.count() == 1  # no duplicate
    assert calls["n"] == 2
    assert fake_conn.close.call_count == 1


def test_create_request_row_integrity_error_not_retried(monkeypatch):
    """A real race (a duplicate in the thread) — IntegrityError is NOT
    retried and propagates to the caller immediately (race handling in
    _process_create is unchanged)."""
    from django.db import IntegrityError

    from core.services.slack_profile import SlackAuthorProfile

    fake_conn = _patch_fake_connection(monkeypatch)
    team = _team("t8")
    calls = {"n": 0}

    def always_conflict(*args, **kwargs):
        calls["n"] += 1
        raise IntegrityError("duplicate key value violates unique constraint")

    monkeypatch.setattr(Request.objects, "create", always_conflict)

    with pytest.raises(IntegrityError):
        create_request._create_request_row(
            team=team,
            zone=None,
            intake_path=None,
            payload=_payload(),
            urgency="normal",
            author_profile=SlackAuthorProfile(name="Автор", department=""),
            duty_user_id=None,
            duty_user_name="",
            question_text="вопрос",
            sla_deadline=None,
            routed_calendar=None,
        )

    assert calls["n"] == 1  # no retry
    assert fake_conn.close.call_count == 0


def test_create_mirror_event_row_retries_on_db_blip(monkeypatch):
    from core.services import mirror_pipeline

    fake_conn = _patch_fake_connection(monkeypatch)
    team = _team("t9")
    req = _request(team)
    calls = {"n": 0}

    from core.models import MirrorEvent

    real_create = MirrorEvent.objects.create

    def flaky_create(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("SSL SYSCALL error: EOF detected")
        return real_create(*args, **kwargs)

    monkeypatch.setattr(MirrorEvent.objects, "create", flaky_create)

    mev = mirror_pipeline._create_mirror_event_row(
        req, src_ts="100.1", src_channel_id="C_SRC", dst_channel_id="C_INT"
    )

    assert MirrorEvent.objects.filter(pk=mev.id).exists()
    assert MirrorEvent.objects.count() == 1
    assert calls["n"] == 2
    assert fake_conn.close.call_count == 1


def test_create_intake_outcome_log_retries_on_db_blip(monkeypatch):
    from core.models import IntakeOutcomeLog, IntakePath, Zone, ZoneOutcomeType

    fake_conn = _patch_fake_connection(monkeypatch)
    team = _team("t10")
    path = IntakePath.objects.create(team=team, name="Путь", sort_order=0)
    zone = Zone.objects.create(
        team=team, name="Домен", intake_path=path,
        outcome_type=ZoneOutcomeType.STUB_LINK, is_active=True,
    )
    calls = {"n": 0}
    real_create = IntakeOutcomeLog.objects.create

    def flaky_create(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("SSL SYSCALL error: EOF detected")
        return real_create(*args, **kwargs)

    monkeypatch.setattr(IntakeOutcomeLog.objects, "create", flaky_create)

    create_request._create_intake_outcome_log(
        team=team, path=path, zone=zone, outcome_owner=zone,
        author="U_AUTH", payload=_payload(),
    )

    assert IntakeOutcomeLog.objects.count() == 1  # no duplicate on a single blip
    assert calls["n"] == 2
    assert fake_conn.close.call_count == 1
