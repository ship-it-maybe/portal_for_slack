"""Idempotency primitives — claim-key and conditional_update."""

import pytest
from django.utils import timezone

from core.models import ProcessedEvent, Request, RequestStatus, Team
from core.services.idempotency import (
    claim_key,
    conditional_update,
    mark_processed,
)

pytestmark = pytest.mark.django_db


def test_mark_processed_first_wins():
    assert mark_processed("evt:1") is True
    assert mark_processed("evt:1") is False
    assert ProcessedEvent.objects.filter(event_key="evt:1").count() == 1


def test_claim_key_is_alias():
    assert claim_key is mark_processed


def _team():
    return Team.objects.create(trigger="cu", internal_channel_id="C_CU", created_by="t")


def _request(team, status=RequestStatus.OPEN):
    return Request.objects.create(
        team=team,
        source_channel_id="C1",
        source_root_ts="1.1",
        source_invocation_ts="1.1",
        author_user_id="U1",
        question_text="q",
        status=status,
        last_activity_at=timezone.now(),
    )


def test_conditional_update_claims_once():
    team = _team()
    req = _request(team)
    now = timezone.now()

    first = conditional_update(
        Request.objects.filter(pk=req.pk).exclude(status=RequestStatus.CLOSED),
        status=RequestStatus.CLOSED,
        closed_at=now,
    )
    second = conditional_update(
        Request.objects.filter(pk=req.pk).exclude(status=RequestStatus.CLOSED),
        status=RequestStatus.CLOSED,
        closed_at=now,
    )
    assert first == 1
    assert second == 0  # already closed — precondition no longer holds
    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED
