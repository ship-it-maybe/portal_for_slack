"""Shared with the upgrade preflight. Keep this query compatible with schema 0061."""

from itertools import groupby


def conflicting_requests(requests):
    active = requests.filter(status__in=["open", "answered"]).order_by()
    sources = active.values_list("source_channel_id", "source_root_ts", "pk")
    cards = active.exclude(internal_channel_id="").exclude(internal_thread_ts="").values_list(
        "internal_channel_id", "internal_thread_ts", "pk",
    )
    # UNION counts a thread used on both sides of the same request only once.
    addresses = sources.union(cards).order_by("source_channel_id", "source_root_ts", "pk")
    for _, rows in groupby(addresses.iterator(), key=lambda row: row[:2]):
        ids = [row[2] for row in rows]
        if len(ids) > 1:
            yield ids
