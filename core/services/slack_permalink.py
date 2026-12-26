"""Link directly to request and team threads."""

from __future__ import annotations

from core.models import Request


def slack_archive_permalink(
    channel_id: str,
    message_ts: str,
    *,
    thread_ts: str | None = None,
) -> str:
    ts_anchor = message_ts.replace(".", "")
    url = f"https://slack.com/archives/{channel_id}/p{ts_anchor}"
    if thread_ts:
        url += f"?thread_ts={thread_ts}"
    return url


def source_thread_permalink(req: Request) -> str:
    return slack_archive_permalink(
        req.source_channel_id,
        req.source_invocation_ts,
        thread_ts=req.source_root_ts,
    )


def internal_thread_permalink(req: Request) -> str:
    team = getattr(req, "team", None)
    channel = getattr(req, "internal_channel_id", "") or (team.internal_channel_id if team else "") or ""
    ts = req.internal_thread_ts
    if not channel or not ts:
        return ""
    return slack_archive_permalink(channel, ts, thread_ts=req.source_root_ts if req.single_channel else ts)
