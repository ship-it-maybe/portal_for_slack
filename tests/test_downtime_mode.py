"""Downtime/storm mode — a global kill switch in BotSettings.

While `downtime_mode` is on, ANY command (`!trigger` / `@bot`) must respond
with only the `downtime_message` ephemeral — no wizard, no request, no
mirror. Covers `bolt/handlers/trigger_message.py::_run_flow` (the shared
entry point for `handle_message` and `handle_mention`) and the follow-up
gate in `bolt/handlers/create_request.py::handle_create_button`/
`handle_create_submit` (the request-creating entry points — the "Create
request" button and the final request-creating view_submission).
"""

from unittest.mock import MagicMock

import pytest
from django.utils import timezone
from slack_sdk.errors import SlackApiError

from django.core.exceptions import ValidationError

from bolt.handlers import create_request, trigger_message
from core.models import BotSettings, Request, RequestStatus, Team
from core.services.intake import MAX_TEMPLATE_TEXT_LENGTH
from core.services.payload import encode_payload
from core.services.settings_resolver import bump_version as bump_settings

pytestmark = pytest.mark.django_db


def _team(trigger="qa"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )


def _request(team):
    return Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        question_text="вопрос",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )


def _message_event(text, *, ts="100.2"):
    return {
        "channel": "C_SRC",
        "channel_type": "channel",
        "ts": ts,
        "user": "U1",
        "text": text,
    }


def _mention_event(text, *, ts="100.3"):
    return {
        "channel": "C_SRC",
        "channel_type": "channel",
        "ts": ts,
        "user": "U1",
        "text": text,
    }


def test_downtime_mode_on_short_circuits_message_trigger(monkeypatch):
    """downtime ON → !trigger only sends the message, no request is created."""
    from bolt.handlers import mirror

    bump_settings()
    bs = BotSettings.load()
    bs.downtime_mode = True
    bs.downtime_message = "штормит, пишите в #ops"
    bs.save()

    _team("helpdesk")
    client = MagicMock()
    mirror_calls = []
    monkeypatch.setattr(
        mirror, "handle_possible_mirror", lambda e, c: mirror_calls.append(1)
    )

    event = _message_event("!helpdesk вопрос", ts="100.10")
    was_trigger = trigger_message.handle_message(event, client)
    if not was_trigger:
        mirror.handle_possible_mirror(event, client)

    assert was_trigger is True
    assert mirror_calls == []
    client.chat_postEphemeral.assert_called_once()
    assert client.chat_postEphemeral.call_args.kwargs.get("text") == "штормит, пишите в #ops"
    assert Request.objects.count() == 0


def test_downtime_mode_on_short_circuits_mention_trigger():
    bump_settings()
    bs = BotSettings.load()
    bs.downtime_mode = True
    bs.downtime_message = "штормит, пишите в #ops"
    bs.save()

    _team("helpdesk")
    client = MagicMock()

    trigger_message.handle_mention(_mention_event("<@UBOT> helpdesk вопрос", ts="100.11"), client)

    client.chat_postEphemeral.assert_called_once()
    assert client.chat_postEphemeral.call_args.kwargs.get("text") == "штормит, пишите в #ops"
    assert Request.objects.count() == 0


def test_downtime_message_comes_from_setting_not_hardcoded():
    """The text comes from BotSettings.downtime_message, not a code constant."""
    bump_settings()
    bs = BotSettings.load()
    bs.downtime_mode = True
    bs.downtime_message = "уникальный текст для этого теста 12345"
    bs.save()

    _team("helpdesk")
    client = MagicMock()

    trigger_message.handle_message(_message_event("!helpdesk вопрос", ts="100.12"), client)

    text = client.chat_postEphemeral.call_args.kwargs.get("text")
    assert text == "уникальный текст для этого теста 12345"


def test_downtime_mode_still_respects_rate_limit_storm():
    """The downtime check runs AFTER the rate limit (but after
    mark_processed) — under a storm of repeated triggers, the throttler must
    cut the spam BEFORE hitting the Slack API for the downtime ephemeral,
    not let everything through unthrottled. A unique user_id avoids
    rate_limit.default() state left over from other tests (a
    process-wide singleton)."""
    bump_settings()
    bs = BotSettings.load()
    bs.downtime_mode = True
    bs.downtime_message = "штормит"
    bs.save()

    team = _team("helpdesk")
    team.rate_limit_per_user_per_min = 1
    team.save()

    client = MagicMock()
    user_id = "U_N1_DOWNTIME_RATE_LIMIT"

    trigger_message.handle_message(
        {
            "channel": "C_SRC", "channel_type": "channel", "ts": "100.20",
            "user": user_id, "text": "!helpdesk один",
        },
        client,
    )
    trigger_message.handle_message(
        {
            "channel": "C_SRC", "channel_type": "channel", "ts": "100.21",
            "user": user_id, "text": "!helpdesk два",
        },
        client,
    )

    texts = [c.kwargs.get("text") for c in client.chat_postEphemeral.call_args_list]
    assert texts[0] == "штормит"
    # The second call from the same user within a minute is stopped by the
    # rate limit before it would reach the downtime check — NOT a repeat
    # "storm" message.
    assert texts[1] != "штормит"
    assert Request.objects.count() == 0


def test_downtime_mode_off_runs_normal_flow():
    """downtime OFF (default) → the normal flow, as before — the create-prompt
    message in the thread."""
    bump_settings()
    BotSettings.load()  # downtime_mode default False, untouched

    _team("helpdesk")
    client = MagicMock()

    trigger_message.handle_message(_message_event("!helpdesk вопрос", ts="100.13"), client)

    client.chat_postMessage.assert_called_once()
    text = client.chat_postMessage.call_args.kwargs.get("text") or ""
    assert "Создать запрос" in text
    assert Request.objects.count() == 0  # the request is created later, via the button


def test_create_prompt_log_pseudonymizes_user_id(caplog):
    """The "create-prompt ... sent" log line used to log the author's raw
    Slack user ID. At this step Request doesn't exist yet (it's only a
    prompt) — pseudonymization is used instead of req.id as the
    correlation key."""
    import logging

    bump_settings()
    BotSettings.load()
    _team("helpdesk")
    client = MagicMock()

    app_logger = logging.getLogger("support_comms")
    previous_level = app_logger.level
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    caplog.set_level(logging.INFO)
    try:
        trigger_message.handle_message(
            {
                "channel": "C_SRC", "channel_type": "channel", "ts": "100.15",
                "user": "U_SECRET_AUTHOR", "text": "!helpdesk вопрос",
            },
            client,
        )
    finally:
        app_logger.removeHandler(caplog.handler)
        app_logger.setLevel(previous_level)

    logged_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "U_SECRET_AUTHOR" not in logged_text
    assert "create-prompt message sent" in logged_text


def test_downtime_mode_on_still_skips_when_active_request_exists():
    """Downtime is checked earlier — before the DB lookup for team/active request."""
    bump_settings()
    bs = BotSettings.load()
    bs.downtime_mode = True
    bs.downtime_message = "штормит"
    bs.save()

    team = _team("helpdesk")
    _request(team)
    client = MagicMock()

    trigger_message.handle_message(
        {
            "channel": "C_SRC",
            "channel_type": "channel",
            "thread_ts": "100.0",
            "ts": "100.14",
            "user": "U1",
            "text": "!helpdesk ещё раз",
        },
        client,
    )

    client.chat_postEphemeral.assert_called_once()
    assert client.chat_postEphemeral.call_args.kwargs.get("text") == "штормит"


def _create_button_body(team, *, prompt_ts="100.5"):
    payload = {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "100.1",
        "invocation_ts": "100.1",
        "author": "U_AUTHOR",
        "tail": "помогите",
    }
    return {
        "trigger_id": "T1",
        "user": {"id": "U_AUTHOR"},
        "actions": [{"value": encode_payload(payload)}],
        "container": {
            "type": "message",
            "channel_id": "C_SRC",
            "message_ts": prompt_ts,
            "thread_ts": "100.1",
        },
    }


def test_downtime_mode_blocks_create_button_no_modal_opened():
    """The block_actions "Create request" button while downtime is active
    must not open the modal — the prompt message is edited in place into the
    downtime text (same pattern as _notify_author_failure)."""
    bump_settings()
    bs = BotSettings.load()
    bs.downtime_mode = True
    bs.downtime_message = "штормит, кнопки не работают"
    bs.save()

    team = _team("helpdesk")
    client = MagicMock()

    create_request.handle_create_button(
        MagicMock(), _create_button_body(team), client
    )

    client.views_open.assert_not_called()
    client.chat_update.assert_called_once()
    kwargs = client.chat_update.call_args.kwargs
    assert kwargs["channel"] == "C_SRC"
    assert kwargs["ts"] == "100.5"
    assert kwargs["text"] == "штормит, кнопки не работают"


def test_downtime_mode_create_button_falls_back_when_the_prompt_is_gone():
    """The prompt is edited by channel+ts, which — unlike the former
    `response_url` — never expires, so the class of bug where a stale URL
    silently 404'd and the author got nothing is structurally gone.
    `chat.update` can still fail if the message itself was deleted by hand;
    the downtime text must not disappear with it, so it lands in the same
    thread as an ordinary message."""
    bump_settings()
    bs = BotSettings.load()
    bs.downtime_mode = True
    bs.downtime_message = "штормит, кнопки не работают"
    bs.save()

    team = _team("helpdesk")
    client = MagicMock()
    client.chat_update.side_effect = SlackApiError(
        message="gone", response={"error": "message_not_found"}
    )

    create_request.handle_create_button(
        MagicMock(), _create_button_body(team), client
    )

    client.views_open.assert_not_called()
    client.chat_postMessage.assert_called_once()
    kwargs = client.chat_postMessage.call_args.kwargs
    assert kwargs["channel"] == "C_SRC"
    assert kwargs["thread_ts"] == "100.1"
    assert kwargs["text"] == "штормит, кнопки не работают"


def test_downtime_mode_off_create_button_opens_modal_as_before():
    """Symmetry: downtime OFF (default) — the button behaves as before."""
    bump_settings()
    BotSettings.load()  # downtime_mode default False

    team = _team("helpdesk")
    client = MagicMock()

    create_request.handle_create_button(MagicMock(), _create_button_body(team), client)

    client.views_open.assert_called_once()


def test_downtime_mode_blocks_final_submit_no_request_created():
    """The final request-creating view_submission (Request + mirror to
    internal) while downtime is active must not create a record or post to
    Slack — ack returns a modal error with the downtime text, the author
    stays in the modal with feedback instead of a silent failure."""
    bump_settings()
    bs = BotSettings.load()
    bs.downtime_mode = True
    bs.downtime_message = "штормит, заявки не создаются"
    bs.save()

    team = _team("helpdesk")
    payload = {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "100.1",
        "invocation_ts": "100.1",
        "author": "U_AUTHOR",
        "tail": "помогите",
    }
    view = {"state": {"values": {}}, "private_metadata": encode_payload(payload)}
    client = MagicMock()
    ack = MagicMock()

    create_request.handle_create_submit(ack, {}, view, client)

    ack.assert_called_once_with(
        response_action="errors",
        errors={create_request.CREATE_DETAILS_BLOCK: "штормит, заявки не создаются"},
    )
    assert Request.objects.count() == 0
    client.chat_postMessage.assert_not_called()


def test_downtime_message_at_limit_is_ok():
    bump_settings()
    bs = BotSettings.load()
    bs.downtime_message = "D" * MAX_TEMPLATE_TEXT_LENGTH
    bs.full_clean()  # must not raise — exactly at the boundary


def test_downtime_message_over_limit_rejected():
    bump_settings()
    bs = BotSettings.load()
    bs.downtime_message = "D" * (MAX_TEMPLATE_TEXT_LENGTH + 1)
    with pytest.raises(ValidationError):
        bs.full_clean()


def test_new_botsettings_default_matches_migration_neutral_default():
    """A fresh BotSettings (clean DB) gets exactly the neutral text set by
    migration 0054's NEW_DEFAULT — a single source, no internal channel."""
    import importlib

    migration = importlib.import_module(
        "core.migrations.0054_neutral_downtime_message_default"
    )

    bump_settings()
    bs = BotSettings.load()
    assert bs.downtime_message == migration.NEW_DEFAULT


def test_migration_0054_backfills_old_default_only(monkeypatch):
    """Migration 0054: the string is backfilled ONLY if its SHA-256 matches
    the recorded hash of the old default. The test checks the hash-compare
    mechanism itself against a synthetic value: a made-up text is
    substituted and the expected hash is patched to match it. Manual admin
    customization isn't overwritten (see the neighboring test).

    Evidence: core/migrations/0054_neutral_downtime_message_default.py.
    """
    import hashlib
    import importlib

    from django.apps import apps as real_apps

    migration = importlib.import_module(
        "core.migrations.0054_neutral_downtime_message_default"
    )

    fake_old_default = "синтетический текст старого дефолта — только для теста"
    monkeypatch.setattr(
        migration,
        "_OLD_DEFAULT_SHA256",
        hashlib.sha256(fake_old_default.encode("utf-8")).hexdigest(),
    )

    bump_settings()
    bs = BotSettings.load()
    bs.downtime_message = fake_old_default
    bs.save()

    migration.backfill_neutral_downtime_message(real_apps, None)
    bs.refresh_from_db()
    assert bs.downtime_message == migration.NEW_DEFAULT

    # Idempotency: a repeat run changes nothing and doesn't fail.
    migration.backfill_neutral_downtime_message(real_apps, None)
    bs.refresh_from_db()
    assert bs.downtime_message == migration.NEW_DEFAULT


def test_migration_0054_does_not_overwrite_admin_customized_message():
    """A value other than the old default (the admin already set their
    own) is left untouched by the migration."""
    import importlib

    from django.apps import apps as real_apps

    migration = importlib.import_module(
        "core.migrations.0054_neutral_downtime_message_default"
    )

    bump_settings()
    bs = BotSettings.load()
    bs.downtime_message = "наш собственный текст про инцидент, пишите в #incidents"
    bs.save()

    migration.backfill_neutral_downtime_message(real_apps, None)
    bs.refresh_from_db()
    assert bs.downtime_message == "наш собственный текст про инцидент, пишите в #incidents"
