"""Exercise public API calls to verify each Slack scope in the example manifest."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "examples/slack-app-manifest.json"

# A scope is justified only by a Slack Web API call observed while executing
# production code. Public and private channel variants share Slack methods but
# require separate grants, so both map to the same behavioral evidence.
SCOPE_CALL_CONTRACTS: dict[str, set[str]] = {
    "users.profile:read": {"users_profile_get"},
    "channels:history": {"conversations_replies"},
    "channels:read": {"conversations_info"},
    "chat:write": {"chat_postMessage"},
    "files:read": {"files_info"},
    "files:write": {"files_upload_v2"},
    "groups:history": {"conversations_replies"},
    "groups:read": {"conversations_info"},
    "reactions:write": {"reactions_add", "reactions_remove"},
    "users:read": {"users_info"},
    "users:read.email": {"users_lookupByEmail"},
}
EVENT_SCOPE_CONTRACTS = {"app_mentions:read": "app_mention"}

# Scopes/events with no calling site anywhere in the code. If one of these
# reappears in the manifest, the test fails immediately with a clear message
# instead of silently accumulating as an unused grant.
FORBIDDEN_BOT_SCOPES = {"im:history", "im:read", "reactions:read", "team:read"}
FORBIDDEN_BOT_EVENTS = {"message.im", "message.mpim"}


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def observed_slack_calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[dict]]:
    """Exercise one real production path for every granted REST-backed scope."""
    from bolt.handlers import answer
    from core.models import Request, RequestStatus
    from core.services import internal_card_status, mirror_files, ops_notify, slack_profile
    from core.services import slack_setup_check
    from core.services.duty import google_calendar
    import core.slack_client as core_slack_client

    client = MagicMock()
    client.users_info.return_value = {"user": {"profile": {}}}
    client.users_profile_get.return_value = {"profile": {}}
    client.conversations_replies.return_value = {"messages": []}
    client.auth_test.return_value = {"user": "support-bot"}
    client.conversations_info.return_value = {
        "channel": {"is_member": True, "name": "support"}
    }
    client.files_info.return_value = {"file": {}}
    client.files_upload_v2.return_value = {"files": []}
    client.users_lookupByEmail.return_value = {"user": {"id": "U-support"}}

    monkeypatch.setattr(mirror_files, "_safe_cache_get", lambda _key: None)
    monkeypatch.setattr(mirror_files, "_safe_cache_set", lambda *_args: None)
    monkeypatch.setattr(slack_profile, "_safe_cache_get", lambda _key: None)
    monkeypatch.setattr(slack_profile, "_safe_cache_set", lambda *_args: None)
    monkeypatch.setattr(slack_profile, "get_department_field_id", lambda: "")
    monkeypatch.setattr(core_slack_client, "slack_client", client)

    slack_profile.fetch_author_profile(client, "U-author")
    mirror_files.collect_thread_image_files(
        client, channel_id="C-source", thread_ts="100.0"
    )
    slack_setup_check.run_connectivity_check("C-internal")
    ops_notify.send_ops_slack_message(client, "C-ops", "health check")
    source_request = cast(
        Request,
        SimpleNamespace(source_channel_id="C-source", source_root_ts="100.0"),
    )
    answer._post_source_answer(
        client,
        source_request,
        "answer",
        anonymous_username="Team !help",
    )
    mirror_files._resolve_file_url(client, {"id": "F-source"})
    mirror_files.upload_file_to_channel(
        client,
        channel_id="C-source",
        thread_ts="100.0",
        filename="answer.txt",
        content=b"answer",
    )
    reaction_request = Request(
        id=1,
        status=RequestStatus.OPEN,
        internal_thread_ts="200.0",
        internal_channel_id="C-internal",
    )
    internal_card_status.sync_internal_card_reactions(client, reaction_request)
    google_calendar.email_to_slack_user(client, "support@example.com")

    observed: dict[str, list[dict]] = {}
    for slack_call in client.mock_calls:
        method = slack_call[0]
        if method:
            observed.setdefault(method, []).append(dict(slack_call.kwargs))
    return observed


def test_no_forbidden_scopes_requested(manifest):
    bot_scopes = set(manifest["oauth_config"]["scopes"]["bot"])
    leaked = bot_scopes & FORBIDDEN_BOT_SCOPES
    assert not leaked, f"Manifest requests forbidden, unused scopes: {leaked}"


def test_no_forbidden_bot_events(manifest):
    events = set(manifest["settings"]["event_subscriptions"]["bot_events"])
    leaked = events & FORBIDDEN_BOT_EVENTS
    assert not leaked, f"Manifest subscribes to forbidden DM events: {leaked}"


def test_every_granted_scope_has_behavioral_evidence(manifest, observed_slack_calls):
    bot_scopes = set(manifest["oauth_config"]["scopes"]["bot"])
    bot_events = set(manifest["settings"]["event_subscriptions"]["bot_events"])
    known_scopes = set(SCOPE_CALL_CONTRACTS) | set(EVENT_SCOPE_CONTRACTS) | {
        "chat:write.customize"
    }

    unknown = bot_scopes - known_scopes
    assert not unknown, f"Scopes have no behavioral contract: {unknown}"

    missing_calls = {
        scope: sorted(methods - observed_slack_calls.keys())
        for scope, methods in SCOPE_CALL_CONTRACTS.items()
        if scope in bot_scopes and not methods.issubset(observed_slack_calls)
    }
    missing_events = {
        scope: event
        for scope, event in EVENT_SCOPE_CONTRACTS.items()
        if scope in bot_scopes and event not in bot_events
    }
    assert not missing_calls, f"Granted scopes lack observed production calls: {missing_calls}"
    assert not missing_events, f"Granted event scopes lack subscriptions: {missing_events}"


def test_chat_write_customize_is_exercised(manifest, observed_slack_calls):
    bot_scopes = set(manifest["oauth_config"]["scopes"]["bot"])
    if "chat:write.customize" not in bot_scopes:
        pytest.skip("chat:write.customize is not granted")

    posts = observed_slack_calls.get("chat_postMessage", [])
    assert any(
        post.get("username") == "Team !help"
        and post.get("icon_emoji") == ":robot_face:"
        for post in posts
    ), "chat:write.customize is granted but no production post supplies identity overrides"
