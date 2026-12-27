"""Resolve a Slack thread without ever choosing one of two possible destinations."""

import logging

from django.db.models import Q, QuerySet
from django.utils.translation import gettext as _

from core.models import Request, RequestStatus

logger = logging.getLogger("support_comms.routing")

ACTIVE = (RequestStatus.OPEN, RequestStatus.ANSWERED)


class AmbiguousThread(Exception):
    """Requires operator review before forwarding messages."""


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
