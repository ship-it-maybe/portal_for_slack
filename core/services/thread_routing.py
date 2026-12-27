"""Resolve a Slack thread without ever choosing one of two possible destinations."""

import logging

from django.db import connection
from django.db.models import Q, QuerySet
from django.utils.translation import gettext as _

from core.models import Request, RequestStatus

logger = logging.getLogger("support_comms.routing")

ACTIVE = (RequestStatus.OPEN, RequestStatus.ANSWERED)


class AmbiguousThread(Exception):
    """Requires operator review before forwarding messages."""


class ThreadInUse(ValueError):
    """Another active request already owns this source or card thread."""


def one_route(requests: QuerySet[Request]) -> Request | None:
    matches = list(requests[:2])
    if len(matches) > 1:
        logger.error("Conflicting requests #%s and #%s. Run review_request_routes.", matches[0].pk, matches[1].pk)
        raise AmbiguousThread
    return matches[0] if matches else None


def thread_match(channel: str, root_ts: str) -> Q:
    return Q(source_channel_id=channel, source_root_ts=root_ts) | Q(
        internal_channel_id=channel, internal_thread_ts=root_ts,
    )


def active_routes(channel: str, root_ts: str) -> QuerySet[Request]:
    return Request.objects.filter(thread_match(channel, root_ts), status__in=ACTIVE)


def other_route_message() -> str:
    return _("This thread already has an active request. Start a new thread to contact another team.")


def reserve_threads(*addresses: tuple[str, str], owner_id: int | None = None) -> None:
    """Check ownership and serialize claims until the caller commits.

    A unique index on source addresses cannot catch a card becoming another
    request's source. Lock both kinds by address, in a stable order on reopen.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("Reserving a Slack thread requires a transaction.")
    match = Q()
    with connection.cursor() as cursor:
        for channel, ts in sorted(set(addresses)):
            if channel and ts:
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"portal-thread:{channel}:{ts}"],
                )
                match |= thread_match(channel, ts)
    if not match:
        return
    active = Request.objects.filter(match, status__in=ACTIVE)
    if owner_id is not None:
        active = active.exclude(pk=owner_id)
    if active.exists():
        raise ThreadInUse(other_route_message())


def reserve_reopen(req: Request) -> None:
    reserve_threads(
        (req.source_channel_id, req.source_root_ts), (req.internal_channel_id, req.internal_thread_ts),
        owner_id=req.pk,
    )
