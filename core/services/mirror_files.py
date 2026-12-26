"""Transfer files between Slack threads and list images eligible for a reply."""

from __future__ import annotations

import logging
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from django.core.cache import cache
from django.db.models import QuerySet
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient

from core.models import MirrorDirection, MirrorEvent, MirrorFilesStatus
from core.services.slack_delivery import definite_rejection

logger = logging.getLogger("support_comms.mirror")


# Tolerate Redis being unavailable — same technique as
# settings_resolver._safe_cache_get/_safe_cache_set. A cache failure on this
# path must not break opening the modal or submitting an answer — degrade to
# a direct scan instead.
def _safe_cache_get(key: str) -> Any:
    try:
        return cache.get(key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("mirror files cache get failed (%s): %s — fallback to scan", key, exc)
        return None


def _safe_cache_set(key: str, value: Any, ttl: int) -> None:
    try:
        cache.set(key, value, ttl)
    except Exception as exc:  # noqa: BLE001
        logger.warning("mirror files cache set failed (%s): %s", key, exc)

MIRROR_FILES_MAX_ATTEMPTS = 5
MIRROR_MAX_FILE_BYTES = 50 * 1024 * 1024

_THREAD_SCAN_MAX_PAGES = 50

_THREAD_IMAGE_SCAN_TTL_SEC = 15

PERMANENT_SLACK_ERRORS = frozenset(
    {
        "missing_scope",
        "not_authed",
        "invalid_auth",
        "account_inactive",
        "token_revoked",
        "token_expired",
        "no_permission",
        "access_denied",
        "channel_not_found",
        "not_in_channel",
        "is_archived",
        "file_not_found",
        "file_deleted",
        "file_not_visible",
    }
)


class MirrorFileTooLargeError(Exception):
    """The file exceeds the configured transfer limit."""


class MirrorFileDownloadError(Exception):
    """The download URL returned an error page instead of a file."""


@dataclass(frozen=True)
class MirrorFilesUploadResult:
    uploaded: list[str]
    failed: list[str]
    error: str | None
    permanent: bool = False
    needed_scopes: list[str] = field(default_factory=list)
    file_message_ts: list[str] = field(default_factory=list)
    uncertain: bool = False


def client_supports_files_v2(client: WebClient) -> bool:
    return callable(getattr(client, "files_upload_v2", None))


def _scope_hint(exc: SlackApiError) -> tuple[str, list[str]]:
    resp = getattr(exc, "response", None)
    if not resp:
        return "", []
    needed = resp.get("needed") or ""
    provided = resp.get("provided") or ""
    needed_list = [s.strip() for s in str(needed).split(",") if s.strip()]
    if not needed:
        return "", needed_list
    hint = f" (needed scope: {needed}; provided: {provided})"
    return hint, needed_list


def _is_slack_host(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host == "slack.com" or host.endswith(".slack.com")


class _SlackTokenRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Never forward a Slack authorization header to an unrelated redirect host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and not _is_slack_host(newurl):
            new.remove_header("Authorization")
        return new


_slack_download_opener = urllib.request.build_opener(_SlackTokenRedirectHandler)


def _download_slack_file(url: str, token: str, *, max_bytes: int = MIRROR_MAX_FILE_BYTES) -> bytes:
    if not _is_slack_host(url):
        raise MirrorFileDownloadError(
            "Cannot send a Slack token to an untrusted file host."
        )
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with _slack_download_opener.open(request, timeout=60) as response:
        content_type = (response.headers.get("Content-Type") or "").lower()
        declared = response.headers.get("Content-Length")
        logger.info(
            "mirror file download response content_type=%s content_length=%s url=%s",
            content_type or "?",
            declared or "?",
            urllib.parse.urlsplit(url)._replace(query="", fragment="").geturl(),
        )
        if declared is not None:
            try:
                if int(declared) > max_bytes:
                    raise MirrorFileTooLargeError(f"{declared} bytes > {max_bytes}")
            except (TypeError, ValueError):
                pass
        content = response.read(max_bytes + 1)
        if len(content) > max_bytes:
            raise MirrorFileTooLargeError(f">{max_bytes} bytes")
        if content_type.startswith("text/html"):
            raise MirrorFileDownloadError(
                "Slack returned HTML instead of file data. Check the files:read scope."
            )
        return content


def _uploaded_file_id(resp: object) -> str:
    try:
        data = resp.data if hasattr(resp, "data") else resp  # type: ignore[attr-defined]
        files = data.get("files") if isinstance(data, dict) else None
        if files:
            return files[0].get("id", "") or ""
        file_obj = data.get("file") if isinstance(data, dict) else None
        if isinstance(file_obj, dict):
            return file_obj.get("id", "") or ""
    except Exception:  # noqa: BLE001
        pass
    return ""


def _share_ts_from_file(file_obj: dict, channel_id: str) -> str:
    shares = file_obj.get("shares") or {}
    for visibility in ("private", "public"):
        channel_shares = (shares.get(visibility) or {}).get(channel_id) or []
        for entry in channel_shares:
            ts = entry.get("ts") or ""
            if ts:
                return ts
    return ""


def _message_ts_from_upload_response(resp: object, channel_id: str) -> str:
    """Find the destination message timestamp in the upload's share metadata."""
    data = resp.data if hasattr(resp, "data") else resp  # type: ignore[attr-defined]
    if not isinstance(data, dict):
        return ""
    candidates: list[dict] = []
    files = data.get("files")
    if isinstance(files, list):
        candidates.extend(f for f in files if isinstance(f, dict))
    file_obj = data.get("file")
    if isinstance(file_obj, dict):
        candidates.append(file_obj)
    for item in candidates:
        ts = _share_ts_from_file(item, channel_id)
        if ts:
            return ts
    return ""


def upload_file_to_channel(
    client: WebClient,
    *,
    channel_id: str,
    thread_ts: str,
    filename: str,
    content: bytes,
    title: str | None = None,
) -> tuple[str, str]:
    resp = client.files_upload_v2(
        channel=channel_id,
        thread_ts=thread_ts,
        filename=filename,
        content=content,
        title=title or filename,
        request_file_info=False,
    )
    return (
        _uploaded_file_id(resp),
        _message_ts_from_upload_response(resp, channel_id),
    )


def _resolve_file_url(client: WebClient, entry: dict) -> tuple[str, str, str, int | None]:
    file_id = entry.get("id") or ""
    url = entry.get("url_private_download") or entry.get("url_private") or ""
    filename = entry.get("name") or entry.get("title") or "attachment"
    title = entry.get("title") or filename
    size = entry.get("size")
    if url:
        return url, filename, title, size

    if callable(getattr(client, "files_info", None)):
        logger.info("mirror file %s: no url in payload — falling back to files.info", file_id)
        info = client.files_info(file=file_id)
        file_obj = info.get("file") or {}
        url = file_obj.get("url_private_download") or file_obj.get("url_private") or ""
        filename = file_obj.get("name") or filename
        title = file_obj.get("title") or title
        size = file_obj.get("size") or size
    return url, filename, title, size


def upload_mirror_files(
    client: WebClient,
    *,
    channel_id: str,
    thread_ts: str,
    files: list[dict],
    already_uploaded: list[str] | None = None,
    require_confirmation: bool = False,
) -> MirrorFilesUploadResult:
    if not client_supports_files_v2(client):
        logger.error(
            "mirror upload aborted: client lacks files v2 API (files_upload_v2) channel=%s",
            channel_id,
        )
        return MirrorFilesUploadResult(
            uploaded=[],
            failed=[fid for f in files if (fid := f.get("id"))],
            error="client lacks files v2 API",
        )

    token = getattr(client, "token", None) or ""
    done = list(already_uploaded or [])
    uploaded: list[str] = []
    failed: list[str] = []
    file_message_ts: list[str] = []
    last_error: str | None = None
    permanent = False
    uncertain = False
    needed_scopes: list[str] = []

    for entry in files:
        file_id = entry.get("id")
        if not file_id or file_id in done:
            continue
        uploading = False
        try:
            url, filename, title, size = _resolve_file_url(client, entry)
            if not url or not token:
                failed.append(file_id)
                last_error = f"{file_id}: no download url"
                logger.warning(
                    "mirror file skip: no download url file=%s token=%s",
                    file_id,
                    "yes" if token else "MISSING",
                )
                continue

            logger.info(
                "mirror file %s download start filename=%s declared_size=%s",
                file_id,
                filename,
                size,
            )
            _t_dl = time.monotonic()
            content = _download_slack_file(url, token)
            _dl_dt = time.monotonic() - _t_dl
            logger.info(
                "mirror file %s download done bytes=%s dt=%.2fs",
                file_id,
                len(content),
                _dl_dt,
            )

            _t_up = time.monotonic()
            uploading = True
            new_id, msg_ts = upload_file_to_channel(
                client,
                channel_id=channel_id,
                thread_ts=thread_ts,
                filename=filename,
                content=content,
                title=title,
            )
            if require_confirmation and not new_id:
                uncertain = True
                failed.append(file_id)
                last_error = "File upload not confirmed"
                continue
            logger.info(
                "mirror file %s upload_v2 OK new_file_id=%s msg_ts=%s dt=%.2fs channel=%s thread_ts=%s",
                file_id,
                new_id or "?",
                msg_ts or "?",
                time.monotonic() - _t_up,
                channel_id,
                thread_ts,
            )
            uploaded.append(file_id)
            if msg_ts:
                file_message_ts.append(msg_ts)
        except MirrorFileTooLargeError as exc:
            if require_confirmation:
                failed.append(file_id)
                permanent = True
                last_error = "File too large"
            else:
                uploaded.append(file_id)
            logger.warning("mirror file skipped (too large) file=%s: %s", file_id, exc)
        except MirrorFileDownloadError as exc:
            failed.append(file_id)
            permanent = True
            last_error = f"{file_id}: {exc}"
            logger.error("mirror file download blocked file=%s: %s", file_id, exc)
        except SlackApiError as exc:
            err = exc.response.get("error") if exc.response else str(exc)
            if require_confirmation and uploading and not definite_rejection(exc):
                uncertain = True
            hint, needed = _scope_hint(exc)
            failed.append(file_id)
            last_error = f"{file_id}: {err}{hint}"
            if needed:
                needed_scopes.extend(needed)
            if err in PERMANENT_SLACK_ERRORS:
                permanent = True
                logger.error(
                    "mirror file upload PERMANENT failure file=%s: %s%s",
                    file_id,
                    err,
                    hint,
                )
            else:
                logger.exception(
                    "mirror file upload failed (transient?) file=%s: %s", file_id, err
                )
        except Exception as exc:  # noqa: BLE001
            if require_confirmation and uploading:
                uncertain = True
            failed.append(file_id)
            last_error = f"{file_id}: {exc}"
            logger.exception("mirror file upload error file=%s", file_id)

    return MirrorFilesUploadResult(
        uploaded=uploaded,
        failed=failed,
        error=last_error,
        permanent=permanent,
        needed_scopes=list(dict.fromkeys(needed_scopes)),
        file_message_ts=file_message_ts,
        uncertain=uncertain,
    )


def file_ids_from_entries(files: list[dict]) -> list[str]:
    return [fid for f in files if (fid := f.get("id"))]


_IMAGE_FILETYPES = frozenset({"png", "jpg", "jpeg", "gif", "webp"})


def _is_image_file(entry: dict) -> bool:
    mimetype = (entry.get("mimetype") or "").lower()
    if mimetype.startswith("image/"):
        return True
    return (entry.get("filetype") or "").lower() in _IMAGE_FILETYPES


def _mirrored_internal_events(request_id: int | None) -> QuerySet[MirrorEvent]:
    if request_id is None:
        return MirrorEvent.objects.none()
    return MirrorEvent.objects.filter(
        request_id=request_id,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
    ).exclude(dst_ts="")


def _mirrored_internal_message_ts(request_id: int | None) -> set[str]:
    ts: set[str] = set()
    for mev in _mirrored_internal_events(request_id):
        if mev.dst_ts:
            ts.add(mev.dst_ts)
        ts.update(mev.file_dst_ts or [])
    return ts


def _legacy_mirror_file_ts(events: list[MirrorEvent], messages: list[dict]) -> set[str]:
    """Match older uploads that predate explicit destination timestamps."""
    eligible = [
        mev
        for mev in events
        if not mev.file_dst_ts
        and mev.dst_ts
        and mev.expected_file_ids
        and mev.files_status in ("", MirrorFilesStatus.OK)
    ]
    if not eligible:
        return set()
    dst_ts_set = {mev.dst_ts for mev in eligible}
    skip: set[str] = set()
    sorted_msgs = sorted(messages, key=lambda m: float(m.get("ts", 0)))
    prev_ts: str | None = None
    for msg in sorted_msgs:
        ts = msg.get("ts")
        if msg.get("files") and prev_ts in dst_ts_set and ts:
            skip.add(ts)
        if ts:
            prev_ts = ts
    return skip


def _skip_message_ts(
    request_id: int | None, messages: list[dict]
) -> set[str]:
    mirrored = _mirrored_internal_message_ts(request_id)
    if request_id is None:
        return mirrored
    events = list(_mirrored_internal_events(request_id))
    if not events:
        return mirrored
    return mirrored | _legacy_mirror_file_ts(events, messages)


def _is_bot_message(msg: dict) -> bool:
    return bool(msg.get("bot_id")) or msg.get("subtype") == "bot_message"


def _thread_image_scan_cache_key(
    channel_id: str, thread_ts: str, request_id: int | None
) -> str:
    return f"mirror:thread_images:{channel_id}:{thread_ts}:{request_id}"


def collect_thread_image_files(
    client: WebClient,
    *,
    channel_id: str,
    thread_ts: str,
    limit: int = 10,
    request_id: int | None = None,
    refresh: bool = False,
) -> list[dict]:
    """List images a responder can choose to send back."""
    if not channel_id or not thread_ts:
        return []
    if not callable(getattr(client, "conversations_replies", None)):
        return []

    cache_key = _thread_image_scan_cache_key(channel_id, thread_ts, request_id)
    cached = None if refresh else _safe_cache_get(cache_key)
    if cached is not None:
        return _apply_image_limit(cached, limit)

    messages: list[dict] = []
    cursor: str | None = None
    for _ in range(_THREAD_SCAN_MAX_PAGES):
        resp = client.conversations_replies(
            channel=channel_id, ts=thread_ts, limit=200, cursor=cursor
        )
        messages.extend(resp.get("messages") or [])
        cursor = (resp.get("response_metadata") or {}).get("next_cursor") or None
        if not cursor:
            break
    skip_ts = _skip_message_ts(request_id, messages)
    images: list[dict] = []
    seen: set[str] = set()
    for msg in messages:
        if skip_ts and msg.get("ts") in skip_ts:
            continue
        if msg.get("files") and _is_bot_message(msg):
            continue
        for entry in msg.get("files") or []:
            file_id = entry.get("id")
            if not file_id or file_id in seen:
                continue
            if not _is_image_file(entry):
                continue
            seen.add(file_id)
            images.append(
                {
                    "id": file_id,
                    "name": entry.get("name") or entry.get("title") or file_id,
                    "url_private_download": (
                        entry.get("url_private_download") or entry.get("url_private") or ""
                    ),
                    "mimetype": entry.get("mimetype") or "",
                    "size": entry.get("size"),
                }
            )

    _safe_cache_set(cache_key, images, _THREAD_IMAGE_SCAN_TTL_SEC)

    return _apply_image_limit(images, limit)


def _apply_image_limit(images: list[dict], limit: int) -> list[dict]:
    """Keep the most recent images when the picker is full."""
    if limit and len(images) > limit:
        return images[-limit:]
    return images
