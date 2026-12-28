"""The preview and scheduled cleanup use the same cut-off and row filters."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from core.models import IntakeOutcomeLog, MirrorEvent, Request, RequestEpisode, RequestHandover, RequestStatus


class ExpiredData:
    def __init__(self, threshold: datetime) -> None:
        self.closed = Request.objects.filter(
            status=RequestStatus.CLOSED, closed_at__lte=threshold,
        ).filter(
            ~Q(question_text="") | ~Q(question_addition="") | ~Q(author_user_id="") | ~Q(additional_duty_user_ids=[])
        )
        self.open_resolution = Request.objects.filter(
            resolution_workflow=True, status=RequestStatus.OPEN, created_at__lte=threshold,
        ).exclude(question_text="", question_addition="", requested_by_user_id="", author_name="")
        self.episodes = RequestEpisode.objects.filter(
            request__status=RequestStatus.CLOSED, request__closed_at__lte=threshold,
        ).exclude(actor_user_id="", ended_by_user_id="")
        self.handovers = RequestHandover.objects.filter(
            request__status=RequestStatus.CLOSED, request__closed_at__lte=threshold,
        ).exclude(assignee_user_id="")
        self.mirrors = MirrorEvent.objects.filter(request__closed_at__lte=threshold)


@dataclass(frozen=True)
class RetentionImpact:
    days: int
    closed: int
    open_resolution: int
    episodes: int
    handovers: int
    mirrors: int
    outcomes: int

    def __str__(self) -> str:
        return _(
            "At %(days)s days the next cleanup would clear personal data on %(closed)s closed requests, "
            "remove text and display names from %(open_resolution)s open resolution requests, "
            "clear identifiers on %(episodes)s work periods and %(handovers)s handovers, "
            "and delete %(mirrors)s delivery records. Zero makes records eligible immediately. "
            "Slack messages, application logs and %(outcomes)s topic selections are outside this cleanup."
        ) % vars(self)


def retention_impact(days: int) -> RetentionImpact:
    expired = ExpiredData(timezone.now() - timedelta(days=days))
    return RetentionImpact(
        days=days, closed=expired.closed.count(), open_resolution=expired.open_resolution.count(),
        episodes=expired.episodes.count(), handovers=expired.handovers.count(), mirrors=expired.mirrors.count(),
        outcomes=IntakeOutcomeLog.objects.count(),
    )
