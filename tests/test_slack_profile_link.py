"""Slack profile links without @mention."""

from unittest.mock import MagicMock

import pytest
from slack_sdk.errors import SlackApiError

from core.services.slack_profile import (
    fetch_author_profile,
    fetch_user_display_name,
    format_laconic_user_message,
    format_slack_user_profile_link,
)

pytestmark = pytest.mark.django_db


def test_profile_link_with_display_name():
    """Without SLACK_TEAM_ID (absent in the test environment) — degrades to
    a working https link, not `slack://user?team=&id=…`. We don't hardcode
    the scheme here any tighter than `slack_deeplinks.user_link` itself
    produces — `user_link()` is already covered separately in
    test_slack_deeplinks_env.py."""
    from core.slack_deeplinks import user_link

    link = format_slack_user_profile_link("U0TESTUSER1", "Test User")
    assert link.startswith(f"<{user_link('U0TESTUSER1')}")
    assert "U0TESTUSER1" in link
    assert link.endswith("|Test User>")
    assert "<@U0TESTUSER1>" not in link


def test_profile_link_falls_back_to_user_id():
    link = format_slack_user_profile_link("U0TESTUSER1", "")
    assert "|U0TESTUSER1>" in link


def test_profile_link_sanitizes_label():
    link = format_slack_user_profile_link("U1", "Bad|Name<>")
    assert "|Bad Name" in link
    assert "|" not in link.split("|", 1)[1].strip(">")


def test_format_laconic_user_message():
    from core.slack_deeplinks import user_link

    text = format_laconic_user_message("U1", "Sample User", "привет")
    assert text.startswith(f"<{user_link('U1')}")
    assert "Sample User" in text
    assert text.endswith(": привет")
    assert "<@U1>" not in text


def test_internal_post_uses_profile_link_not_mention():
    from bolt.blocks import internal_post
    from core.models import Request, RequestStatus, Team

    team = Team.objects.create(trigger="qa", internal_channel_id="C_INT", created_by="t")
    req = Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="1.0",
        source_invocation_ts="1.0",
        author_user_id="U_AUTH",
        author_name="Иван Петров",
        question_text="q",
        status=RequestStatus.OPEN,
    )
    header = internal_post.build(req)[0]["text"]["text"]
    assert "<@U_AUTH>" not in header
    assert "Иван Петров" in header
    from core.slack_deeplinks import user_link

    assert user_link("U_AUTH") in header


def test_internal_post_escapes_channel_broadcast_in_zone_name():
    """Zone.name/IntakePath.name is admin-editable free text (team admin,
    not superuser), not bot content. Without escape_slack_text,
    `<!channel>`/`<@U…>` in a domain/path name causes a mass ping with
    every request card that lands in that domain."""
    from bolt.blocks import internal_post
    from core.models import Request, RequestStatus, Team, Zone, ZoneOutcomeType

    team = Team.objects.create(trigger="qa4", internal_channel_id="C_INT4", created_by="t")
    zone = Zone.objects.create(
        team=team,
        name="<!channel> & <@U_EVIL> <script>",
        outcome_type=ZoneOutcomeType.MIRROR,
    )
    req = Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="4.0",
        source_invocation_ts="4.0",
        author_user_id="U_AUTH",
        author_name="Иван Петров",
        question_text="q",
        status=RequestStatus.OPEN,
        zone=zone,
    )
    header = internal_post.build(req)[0]["text"]["text"]
    assert "<!channel>" not in header
    assert "<@U_EVIL>" not in header
    assert "<script>" not in header


def test_internal_post_duty_shows_name_when_resolved():
    """A duty officer with duty_user_name renders as `<…|Name>`, not a raw ID."""
    from bolt.blocks import internal_post
    from core.models import Request, RequestStatus, Team

    team = Team.objects.create(trigger="qa", internal_channel_id="C_INT", created_by="t")
    req = Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="2.0",
        source_invocation_ts="2.0",
        author_user_id="U_AUTH",
        duty_user_id="U0000DUTY01",
        duty_user_name="Мария Дежурная",
        question_text="q",
        status=RequestStatus.OPEN,
    )
    header = internal_post.build(req)[0]["text"]["text"]
    assert "<@U0000DUTY01>" not in header
    assert "Мария Дежурная" in header
    from core.slack_deeplinks import user_link

    assert user_link("U0000DUTY01") in header
    assert "U0000DUTY01" not in header.split("Дежурный:")[1].split("\n")[0].split("|")[1]


def test_internal_post_duty_falls_back_to_raw_id_without_name():
    """Without duty_user_name (old records / resolve failed) — falls back to
    the raw ID in the label, current behavior of format_slack_user_profile_link."""
    from bolt.blocks import internal_post
    from core.models import Request, RequestStatus, Team

    team = Team.objects.create(trigger="qa", internal_channel_id="C_INT", created_by="t")
    req = Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="3.0",
        source_invocation_ts="3.0",
        author_user_id="U_AUTH",
        duty_user_id="U0000DUTY01",
        question_text="q",
        status=RequestStatus.OPEN,
    )
    header = internal_post.build(req)[0]["text"]["text"]
    assert "|U0000DUTY01>" in header


def test_duty_ping_uses_real_mention(monkeypatch):
    """The thread post to the duty officer is the one place with a real
    `<@U…>` mention — the duty officer must get notified. The card, on the
    other hand, stays on a profile-link (no ping)."""
    from bolt.handlers import create_request
    from core.models import Request, RequestUrgency, Team

    team = Team.objects.create(trigger="qa", internal_channel_id="C_INT", created_by="t")
    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *a, **k: "U_DUTY")
    monkeypatch.setattr(create_request, "fetch_user_display_name", lambda *a, **k: "Мария Дежурная")

    class _Prof:
        name = "Автор"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.5"}
    payload = {
        "channel": "C_SRC", "thread_ts": "10.0", "invocation_ts": "10.1",
        "author": "U_AUTH", "team_id": team.id,
    }

    create_request._process_create(client, team, payload, None, RequestUrgency.NORMAL, "вопрос")

    req = Request.objects.get(team=team)
    assert req.duty_user_id == "U_DUTY"
    assert req.duty_user_name == "Мария Дежурная"

    # Post #2 — ping to the duty officer in the internal thread: a real mention, not a profile-link.
    ping = client.chat_postMessage.call_args_list[1].kwargs
    assert ping["channel"] == "C_INT"
    assert ping["thread_ts"] == "200.5"
    assert ping["text"] == f":eyes: <@U_DUTY>, #{req.id}."

    # The card (post #1) does NOT ping the duty officer: a named profile-link.
    card = client.chat_postMessage.call_args_list[0].kwargs
    card_text = str(card["blocks"])
    assert "<@U_DUTY>" not in card_text
    assert "Мария Дежурная" in card_text


def test_request_created_log_pseudonymizes_duty_user_id(monkeypatch, caplog):
    """The "request #… created" line is the one anchor linking a Slack
    thread to a request id (see the comment in
    bolt/handlers/create_request.py) — it stays as-is with channels/threads,
    but `duty_user_id` (a specific person's Slack ID) is pseudonymized."""
    import logging

    from bolt.handlers import create_request
    from core.models import Request, RequestUrgency, Team

    team = Team.objects.create(trigger="qa2", internal_channel_id="C_INT2", created_by="t")
    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *a, **k: "U_DUTY_SECRET")
    monkeypatch.setattr(create_request, "fetch_user_display_name", lambda *a, **k: "Мария Дежурная")

    class _Prof:
        name = "Автор"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.6"}
    payload = {
        "channel": "C_SRC2", "thread_ts": "11.0", "invocation_ts": "11.1",
        "author": "U_AUTH2", "team_id": team.id,
    }

    app_logger = logging.getLogger("support_comms")
    previous_level = app_logger.level
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    caplog.set_level(logging.INFO)
    try:
        create_request._process_create(client, team, payload, None, RequestUrgency.NORMAL, "вопрос")
    finally:
        app_logger.removeHandler(caplog.handler)
        app_logger.setLevel(previous_level)

    req = Request.objects.get(team=team)
    assert req.duty_user_id == "U_DUTY_SECRET"  # DB — unchanged

    logged_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "U_DUTY_SECRET" not in logged_text
    assert f"request #{req.id} created" in logged_text


def test_fetch_user_display_name_happy_path():
    client = MagicMock()
    client.users_info.return_value = {
        "user": {"profile": {"real_name_normalized": "Мария Дежурная"}}
    }
    assert fetch_user_display_name(client, "U0000DUTY01") == "Мария Дежурная"


def test_fetch_user_display_name_degrades_on_slack_api_error():
    client = MagicMock()
    client.users_info.side_effect = SlackApiError("user_not_found", {"error": "user_not_found"})
    assert fetch_user_display_name(client, "U_GONE") == ""


def test_fetch_user_display_name_memoized_across_calls():
    """A second resolve of the same user_id is served from cache — one
    users.info call for N lookups, not N."""
    client = MagicMock()
    client.users_info.return_value = {
        "user": {"profile": {"real_name_normalized": "Мария Дежурная"}}
    }

    assert fetch_user_display_name(client, "U_SAME") == "Мария Дежурная"
    assert fetch_user_display_name(client, "U_SAME") == "Мария Дежурная"

    assert client.users_info.call_count == 1


def test_fetch_user_display_name_cache_exception_degrades_to_direct_call(monkeypatch):
    """On a cache failure (Redis unavailable) — don't crash, go straight to the Slack API."""
    import core.services.slack_profile as slack_profile

    def _boom(*args, **kwargs):
        raise RuntimeError("redis down")

    monkeypatch.setattr(slack_profile.cache, "get", _boom)
    monkeypatch.setattr(slack_profile.cache, "set", _boom)

    client = MagicMock()
    client.users_info.return_value = {
        "user": {"profile": {"real_name_normalized": "Иван Иванов"}}
    }

    assert fetch_user_display_name(client, "U_X") == "Иван Иванов"
    assert fetch_user_display_name(client, "U_X") == "Иван Иванов"
    # Cache unavailable — every call goes straight to the API, but the function doesn't crash.
    assert client.users_info.call_count == 2


def test_fetch_author_profile_memoized_across_calls():
    """users.info for fetch_author_profile is memoized too."""
    client = MagicMock()
    client.users_info.return_value = {
        "user": {
            "profile": {
                "real_name_normalized": "Request Author",
                "title": "Инженер",
            }
        }
    }

    first = fetch_author_profile(client, "U_AUTHOR")
    second = fetch_author_profile(client, "U_AUTHOR")

    assert first.name == "Request Author"
    assert second.name == "Request Author"
    assert second.department == first.department
    assert client.users_info.call_count == 1


def test_missing_name_is_not_frozen_in_cache_by_a_present_department():
    """A cached department alone must not prevent retrying the name lookup."""
    client = MagicMock()
    client.users_info.side_effect = SlackApiError(
        message="boom", response={"error": "internal_error"}
    )
    client.users_profile_get.return_value = {
        "profile": {"fields": {}, "title": "Analyst"}
    }

    assert fetch_author_profile(client, "U_FLAKY").name == ""

    # The API recovers; the next call must ask again instead of serving the
    # cached empty name.
    client.users_info.side_effect = None
    client.users_info.return_value = {
        "user": {"profile": {"real_name_normalized": "Request Author"}}
    }
    assert fetch_author_profile(client, "U_FLAKY").name == "Request Author"


def test_fetch_author_profile_different_users_not_cross_cached():
    """The cache keys by user_id — different users don't get mixed up."""
    client = MagicMock()

    def _users_info(user):
        names = {"U1": "Первый", "U2": "Второй"}
        return {"user": {"profile": {"real_name_normalized": names[user]}}}

    client.users_info.side_effect = _users_info

    assert fetch_author_profile(client, "U1").name == "Первый"
    assert fetch_author_profile(client, "U2").name == "Второй"
    assert client.users_info.call_count == 2
