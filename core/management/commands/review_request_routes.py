"""List delivery records needing review and record a manually verified original channel."""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Count, Q

from core.models import Request, RequestStatus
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

        active = Request.objects.filter(status__in=[RequestStatus.OPEN, RequestStatus.ANSWERED])
        conflicts = (
            active.values("source_channel_id", "source_root_ts")
            .annotate(total=Count("pk")).filter(total__gt=1).order_by()
        )
        for group in conflicts.iterator():
            ids = active.filter(
                source_channel_id=group["source_channel_id"], source_root_ts=group["source_root_ts"]
            ).values_list("pk", flat=True)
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
        req.internal_channel_id = channel
        req.save(update_fields=["internal_channel_id"])
