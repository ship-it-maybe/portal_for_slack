"""List delivery records needing review and record a manually verified original channel."""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from core.migrations._active_threads import conflicting_requests
from core.models import Request
from core.services.thread_routing import ACTIVE, ThreadInUse, reserve_threads
from core.team_management import is_slack_channel_id


class Command(BaseCommand):
    help = (
        "List ambiguous routes and missing receipts without contacting Slack. "
        "Only confirm a channel after checking the original card in Slack."
    )

    def add_arguments(self, parser):
        parser.add_argument("--request", type=int, dest="request_id")
        parser.add_argument("--confirm-channel", metavar="CHANNEL_ID")

    def handle(self, **options):
        request_id, channel = options["request_id"], options["confirm_channel"]
        if request_id is not None or channel is not None:
            if not request_id or not channel or not is_slack_channel_id(channel) or len(channel) > 32:
                raise CommandError("Specify both --request NUMBER and --confirm-channel CHANNEL_ID.")
            self._bind(request_id, channel)
            self.stdout.write(f"Recorded the original channel for #{request_id}. No message was sent.")
            return

        for ids in conflicting_requests(Request.objects.all()):
            self.stdout.write("Conflicting active requests: " + ", ".join(f"#{pk}" for pk in ids))

        incomplete = Request.objects.filter(Q(internal_channel_id="") | Q(internal_thread_ts=""))
        self.stdout.write(f"Missing channel or receipt: {incomplete.count()}")
        details = incomplete.only("pk", "status", "internal_channel_id", "internal_thread_ts")
        for req in details.order_by("pk").iterator():
            self.stdout.write(
                f"#{req.pk} {req.status} channel={req.internal_channel_id or 'unknown'} "
                f"card={req.internal_thread_ts or 'unconfirmed'}"
            )

    @transaction.atomic
    def _bind(self, request_id, channel):
        req = Request.objects.select_for_update().filter(pk=request_id).first()
        if req is None:
            raise CommandError("Request not found.")
        if req.internal_channel_id:
            raise CommandError("This request already has a destination. Its card cannot be moved.")
        if req.single_channel and channel != req.source_channel_id:
            raise CommandError("A shared request must stay in its source channel.")
        if req.status in ACTIVE:
            try:
                reserve_threads((channel, req.internal_thread_ts), owner_id=req.pk)
            except ThreadInUse as exc:
                raise CommandError("Another request is active in this thread. Run review_request_routes.") from exc
        req.internal_channel_id = channel
        req.save(update_fields=["internal_channel_id"])
