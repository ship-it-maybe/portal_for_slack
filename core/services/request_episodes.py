"""Keep one episode for each period a request spends open."""

from __future__ import annotations

import logging

from django.db.models import Max
from django.utils import timezone

from core.models import Request, RequestEpisode, RequestEpisodeKind

logger = logging.getLogger("support_comms.episodes")


def _next_seq(req: Request) -> int:
    current = RequestEpisode.objects.filter(request=req).aggregate(Max("seq"))["seq__max"]
    return (current or 0) + 1


def open_episode(
    req: Request,
    kind: str,
    *,
    actor_user_id: str = "",
) -> RequestEpisode | None:
    try:
        return RequestEpisode.objects.create(
            request=req,
            seq=_next_seq(req),
            kind=kind,
            started_at=req.created_at if kind == RequestEpisodeKind.INITIAL else timezone.now(),
            sla_deadline=req.sla_deadline,
            actor_user_id=actor_user_id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("episode open failed for #%s: %s", req.id, exc)
        return None


def open_initial_episode(req: Request) -> RequestEpisode | None:
    if req.resolution_workflow:
        # A late card acknowledgement must never start a second period.
        episode, _ = RequestEpisode.objects.get_or_create(
            request=req, seq=1, defaults={
                "kind": RequestEpisodeKind.INITIAL, "started_at": req.created_at, "sla_deadline": req.sla_deadline,
            },
        )
        return episode
    return open_episode(req, RequestEpisodeKind.INITIAL)


def end_open_episode(req: Request, reason: str) -> None:
    try:
        RequestEpisode.objects.filter(request=req, ended_at__isnull=True).update(
            ended_at=timezone.now(), end_reason=reason
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("episode close failed for #%s: %s", req.id, exc)
