"""Regression tests for message delivery, resolution and timeouts."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.core.cache import cache
from django.utils import timezone
from slack_sdk.errors import SlackApiError
from slack_sdk.web import WebClient as SdkWebClient

from bolt.constants import (
    ANSWER_TEXT_ACTION,
    ANSWER_TEXT_BLOCK,
    CLARIFY_TEXT_ACTION,
    CLARIFY_TEXT_BLOCK,
    CREATE_OTDEL_ACTION,
    CREATE_OTDEL_BLOCK,
    CREATE_ZONE_ACTION,
    CREATE_ZONE_BLOCK,
    INTAKE_PATH_ACTION,
    INTAKE_PATH_BLOCK,
    INTAKE_PATH_MODAL,
)
from bolt.handlers import answer, create_request, mirror
from core.models import (
    IntakePath,
    MirrorDirection,
    MirrorEvent,
    MirrorFilesStatus,
    MirrorTextStatus,
    Request,
    RequestStatus,
    Team,
    Zone,
    ZoneOutcomeType,
)
from core.services import mirror_files, mirror_pipeline, ops_notify
from core.services.mirror_files import collect_thread_image_files
from core.services.payload import encode_payload
from core.slack_deeplinks import user_link

pytestmark = pytest.mark.django_db


def _team(trigger="inc"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t"
    )


def _request(team, **kw):
    defaults = dict(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        author_name="Тест Автор",
        question_text="вопрос",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )
    defaults.update(kw)
    return Request.objects.create(**defaults)


def _thread_event(text="уточнение от автора", *, ts="100.1"):
    return {
        "channel": "C_SRC",
        "channel_type": "channel",
        "thread_ts": "100.0",
        "ts": ts,
        "user": "U_AUTH",
        "text": text,
    }


def _real_sdk_client() -> SdkWebClient:
    return SdkWebClient(token="xoxb-test")


def _wire_replies(client: SdkWebClient, event: dict) -> None:
    client.conversations_replies = MagicMock(  # type: ignore[method-assign]
        return_value={"messages": [event]}
    )


def _image(file_id: str, name: str = "img.png") -> dict:
    return {
        "id": file_id,
        "name": name,
        "mimetype": "image/png",
        "filetype": "png",
        "url_private_download": f"https://files.slack/{file_id}",
        "size": 1234,
    }


@patch("core.services.ops_notify.ops_alerts_enabled", return_value=True)
@patch("core.services.ops_notify.get_ops_alert_channel_id", return_value="C_OPS")
@patch("core.tasks.deliver_mirror.apply_async", side_effect=ImportError("celery broken"))
def test_mirror_schedule_import_error_alerts_with_permalinks(
    mock_apply, mock_channel, mock_enabled, settings
):
    settings.MIRROR_DELIVER_SYNC = False
    team = _team()
    req = _request(team)
    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.8",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.PENDING,
        files_status=MirrorFilesStatus.PENDING,
        text_attempts=0,
    )
    client = MagicMock()
    cache.clear()

    mirror_pipeline.schedule_deliver_mirror(mev.id, client=client)

    mev.refresh_from_db()
    assert mev.dst_ts == ""
    assert mev.text_status == MirrorTextStatus.PENDING
    assert mev.text_attempts == 0
    client.chat_postMessage.assert_called_once()
    posted = client.chat_postMessage.call_args.kwargs["text"]
    assert "постановка зеркала в очередь" in posted
    assert f"#{req.id}" in posted
    assert f"MirrorEvent: `{mev.id}`" in posted
    assert "celery broken" in posted
    assert "https://slack.com/archives/C_SRC" in posted
    assert f"https://slack.com/archives/{team.internal_channel_id}/p2000?thread_ts=200.0" in posted


@patch("core.services.ops_notify.notify_mirror_failure")
def test_mirror_missing_scope_text_ok_files_failed_cross_links(mock_alert):
    team = _team()
    req = _request(team)
    event = _thread_event(text="смотри скрин", ts="100.9")
    event["files"] = [{"id": "F_SCOPE", "name": "image.png"}]

    client = _real_sdk_client()
    _wire_replies(client, event)
    client.chat_postMessage = MagicMock(return_value={"ts": "200.9"})  # type: ignore[method-assign]
    client.files_info = MagicMock(  # type: ignore[method-assign]
        return_value={
            "file": {
                "id": "F_SCOPE",
                "name": "image.png",
                "url_private_download": "https://files/scope",
            }
        }
    )
    client.files_upload_v2 = MagicMock(  # type: ignore[method-assign]
        side_effect=SlackApiError(
            "missing_scope",
            {"ok": False, "error": "missing_scope", "needed": "files:write"},
        )
    )

    with patch.object(mirror_files, "_download_slack_file", return_value=b"png"), patch.object(
        mirror_pipeline, "schedule_deliver_mirror"
    ):
        mirror.handle_possible_mirror(event, client)

    mev = MirrorEvent.objects.get(request=req, src_ts="100.9")
    assert mev.text_status == "ok"
    assert mev.files_status == MirrorFilesStatus.FAILED
    assert "missing_scope" in mev.files_error
    mock_alert.assert_called_once()


def test_mirror_stuck_pending_zero_attempts_health_orphan():
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.2",
        dst_ts="",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        text_status=MirrorTextStatus.PENDING,
        text_attempts=0,
        files_status=MirrorFilesStatus.PENDING,
        files_attempts=0,
    )
    MirrorEvent.objects.all().update(created_at=timezone.now() - timedelta(minutes=15))

    keys = {i.key for i in ops_notify.collect_health_issues()}
    assert "orphan_mirror" in keys


def test_source_message_transient_failure_retries_then_delivers():
    """A transient source-post failure is retried and the message is eventually delivered."""
    team = _team()
    req = _request(team)
    event = _thread_event(text="ещё одно сообщение в тред", ts="100.6")

    client = _real_sdk_client()
    _wire_replies(client, event)
    client.chat_postMessage = MagicMock(  # type: ignore[method-assign]
        side_effect=[
            SlackApiError("err", {"error": "internal_error"}),
            {"ts": "200.6"},
        ]
    )

    mirror.handle_possible_mirror(event, client)

    mev = MirrorEvent.objects.get(request=req, src_ts="100.6")
    assert mev.dst_ts == "200.6"
    assert mev.text_status == MirrorTextStatus.OK
    assert mev.text_attempts == 2
    assert client.chat_postMessage.call_count == 2


def test_answer_starts_with_responder_name(monkeypatch):
    team = _team()
    req = _request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Респондер Тест", department=""),
    )

    view = {
        "id": "V_ANS",
        "state": {
            "values": {
                ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "готово"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_answer_submit(MagicMock(), {"user": {"id": "U_RESP"}}, view, client)

    src_text = next(
        c.kwargs["text"]
        for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    )
    assert "Респондер Тест" in src_text
    assert "готово" in src_text
    assert "<@U_RESP>" not in src_text
    assert "Ответ от" not in src_text


def test_clarification_starts_with_name(monkeypatch):
    team = _team()
    req = _request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Оператор", department=""),
    )

    view = {
        "id": "V_CL",
        "state": {
            "values": {
                CLARIFY_TEXT_BLOCK: {CLARIFY_TEXT_ACTION: {"value": "пришлите лог"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_clarify_submit(MagicMock(), {"user": {"id": "U_RESP"}}, view, client)

    src_text = next(
        c.kwargs["text"]
        for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    )
    assert "пришлите лог" in src_text
    assert "уточнение у автора" not in src_text.lower()
    assert "<@U_RESP>" not in src_text


def test_internal_close_profile_link_and_source_thread(monkeypatch):
    team = _team()
    req = _request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Test User", department=""),
    )

    answer.handle_close_button(
        MagicMock(),
        {"user": {"id": "U_CLOSER"}, "actions": [{"value": str(req.id)}]},
        client,
    )

    close_text = next(
        c.kwargs["text"]
        for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
        and c.kwargs.get("thread_ts") == req.source_root_ts
    )
    assert "<@U_CLOSER>" not in close_text
    assert "Test User" in close_text
    assert user_link("U_CLOSER") in close_text
    assert "/archives/" not in close_text
    assert ":lock:" in close_text
    assert "закрыт" in close_text

    internal_clarify_calls = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == team.internal_channel_id
        and c.kwargs.get("thread_ts") == req.internal_thread_ts
        and "если у тебя важное уточнение" in c.kwargs.get("text", "")
    ]
    assert internal_clarify_calls == []


def test_auto_close_clarify_timer_uses_clarify_hours(monkeypatch):
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    from core.models import BotSettings

    bs = BotSettings.load()
    bs.auto_close_hours = 48
    bs.auto_close_clarify_hours = 1
    bs.save()

    team = _team()
    now = timezone.now()
    old = now - timedelta(hours=10)

    clarified = _request(team, source_root_ts="5.5", source_invocation_ts="5.5")
    Request.objects.filter(pk=clarified.pk).update(
        created_at=old, last_activity_at=old, last_clarify_at=old
    )
    plain_open = _request(team, source_root_ts="6.6", source_invocation_ts="6.6")
    Request.objects.filter(pk=plain_open.pk).update(created_at=old, last_activity_at=old)

    from core.tasks import auto_close_tick

    auto_close_tick()

    clarified.refresh_from_db()
    plain_open.refresh_from_db()
    assert clarified.status == RequestStatus.CLOSED
    assert plain_open.status == RequestStatus.OPEN


def test_answer_clears_last_clarify_at(monkeypatch):
    team = _team()
    req = _request(team)
    req.last_clarify_at = timezone.now() - timedelta(hours=2)
    req.save(update_fields=["last_clarify_at"])

    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Оператор", department=""),
    )

    view = {
        "id": "V_ANS_CLR",
        "state": {
            "values": {
                ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "ответ"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_answer_submit(MagicMock(), {"user": {"id": "U_RESP"}}, view, client)

    req.refresh_from_db()
    assert req.last_clarify_at is None
    assert req.status == RequestStatus.ANSWERED


def test_source_mirror_touch_resets_activity_prevents_close(monkeypatch):
    monkeypatch.setattr("core.tasks.slack_client", MagicMock())
    from core.models import BotSettings

    bs = BotSettings.load()
    bs.auto_close_hours = 1
    bs.save()

    team = _team()
    old = timezone.now() - timedelta(hours=10)
    req = _request(team)
    Request.objects.filter(pk=req.pk).update(created_at=old, last_activity_at=old)

    event = _thread_event(text="новая активность в source", ts="100.55")
    client = _real_sdk_client()
    _wire_replies(client, event)
    client.chat_postMessage = MagicMock(return_value={"ts": "200.55"})  # type: ignore[method-assign]

    mirror.handle_possible_mirror(event, client)

    req.refresh_from_db()
    assert req.last_activity_at > old

    from core.tasks import auto_close_tick

    auto_close_tick()
    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN


@patch("core.services.ops_notify.ops_alerts_enabled", return_value=True)
@patch("core.services.ops_notify.get_ops_alert_channel_id", return_value="C_OPS")
def test_answer_delivery_failure_ops_alert(mock_channel, mock_enabled, monkeypatch):
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.chat_postMessage.side_effect = SlackApiError(
        "err", {"error": "channel_not_found"}
    )
    cache.clear()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Оператор", department=""),
    )

    view = {
        "id": "V_FAIL",
        "state": {
            "values": {
                ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "ответ"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_answer_submit(MagicMock(), {"user": {"id": "U_RESP"}}, view, client)

    ops_posts = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_OPS"
    ]
    assert len(ops_posts) == 1
    alert_text = ops_posts[0].kwargs["text"]
    assert "ответ в исходный тред" in alert_text
    assert "channel_not_found" in alert_text
    assert "https://slack.com/archives/C_SRC" in alert_text


@patch("core.services.ops_notify.ops_alerts_enabled", return_value=True)
@patch("core.services.ops_notify.get_ops_alert_channel_id", return_value="C_OPS")
def test_clarify_delivery_failure_ops_alert(mock_channel, mock_enabled, monkeypatch):
    team = _team()
    req = _request(team)
    client = MagicMock()
    client.chat_postMessage.side_effect = SlackApiError(
        "err", {"error": "not_in_channel"}
    )
    cache.clear()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Оператор", department=""),
    )

    view = {
        "id": "V_CL_FAIL",
        "state": {
            "values": {
                CLARIFY_TEXT_BLOCK: {CLARIFY_TEXT_ACTION: {"value": "уточните"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_clarify_submit(MagicMock(), {"user": {"id": "U_RESP"}}, view, client)

    ops_posts = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_OPS"
    ]
    assert len(ops_posts) == 1
    alert_text = ops_posts[0].kwargs["text"]
    assert "уточнение в исходный тред" in alert_text
    assert "not_in_channel" in alert_text


def test_internal_answer_copy_profile_not_mention(monkeypatch):
    team = _team()
    req = _request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Респондер Тест", department=""),
    )

    view = {
        "id": "V_INT",
        "state": {
            "values": {
                ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "проверьте"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_answer_submit(MagicMock(), {"user": {"id": "U_RESP"}}, view, client)

    int_text = next(
        c.kwargs["text"]
        for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == team.internal_channel_id
        and c.kwargs.get("thread_ts") == req.internal_thread_ts
    )
    assert "проверьте" in int_text
    assert "<@U_RESP>" not in int_text
    assert user_link("U_RESP") in int_text
    assert "Респондер Тест" in int_text
    assert "Отправлено" not in int_text


def test_attachment_picker_excludes_file_dst_ts_messages():
    team = _team()
    req = _request(team)
    MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.5",
        dst_ts="200.5",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
        expected_file_ids=["F_SRC"],
        files_uploaded=["F_SRC"],
        files_status=MirrorFilesStatus.OK,
        file_dst_ts=["200.55"],
    )
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [
            {"ts": "200.5", "text": "mirrored text", "files": []},
            {"ts": "200.55", "files": [_image("F_MIRROR_INT", "from-source.png")]},
            {"ts": "200.6", "files": [_image("F_OPS", "operator.png")]},
        ]
    }

    files = collect_thread_image_files(
        client, channel_id=team.internal_channel_id, thread_ts="200.0", request_id=req.id
    )

    assert [f["id"] for f in files] == ["F_OPS"]


def test_answer_does_not_revert_concurrent_close(monkeypatch):
    """A concurrent close between source posting and answer persistence must win.

    The answer handler conditionally updates the request instead of overwriting CLOSED
    with ANSWERED after a network post.
    """
    team = _team()
    req = _request(team)
    client = MagicMock()
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "mark_processed", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)
    monkeypatch.setattr(
        answer,
        "fetch_author_profile",
        lambda *a, **k: __import__(
            "core.services.slack_profile", fromlist=["SlackAuthorProfile"]
        ).SlackAuthorProfile(name="Респондер Тест", department=""),
    )

    closed_once = {"done": False}

    def _close_during_post(*a, **kw):
        # Simulate a race: while the first source-thread reply is in flight,
        # another worker closes the request through the normal claim-then-act
        # path. Close only once so this represents a bounded race window
        # rather than repeatedly closing on every later chat post.

        if not closed_once["done"]:
            closed_once["done"] = True
            Request.objects.filter(pk=req.id).update(
                status=RequestStatus.CLOSED, closed_at=timezone.now()
            )
        return {"ts": "300.0"}

    client.chat_postMessage = MagicMock(side_effect=_close_during_post)

    view = {
        "id": "V_ANS_RACE",
        "state": {
            "values": {
                ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "готово"}},
            }
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_answer_submit(MagicMock(), {"user": {"id": "U_RESP"}}, view, client)

    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED, (
        "concurrent close must win — answer must not revert CLOSED to ANSWERED"
    )


def test_department_duty_routing_mail_vs_social(monkeypatch):
    """A selected child department determines duty for a mirrored domain.

    Mail and social route to different duty roles while the request remains associated
    with their parent domain.
    """
    captured_roles: list[str] = []

    def _fake_resolve(team, client, calendar_gid=None, role="default"):
        captured_roles.append(role)
        return None

    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", _fake_resolve)

    class _Prof:
        name = "Оператор"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    team = _team("dept")
    path = IntakePath.objects.create(team=team, name="Работа с обращениями")
    domain = Zone.objects.create(
        team=team, name="Работа с обращениями", intake_path=path,
        outcome_type=ZoneOutcomeType.MIRROR, target_channel_id="C_MIRROR",
    )
    mail = Zone.objects.create(
        team=team, name="Почта", intake_path=path, parent=domain, duty_role="mail_lead",
    )
    social = Zone.objects.create(
        team=team, name="Соцсети", intake_path=path, parent=domain, duty_role="social_lead",
    )

    def _payload(thread_ts: str, **kw):
        base = {
            "team_id": team.id,
            "channel": "C_SRC",
            "thread_ts": thread_ts,
            "invocation_ts": thread_ts,
            "author": "U_AUTHOR",
            "tail": "не приходит почта в тикет-систему",
            "response_url": "",
        }
        base.update(kw)
        return base

    def _client():
        client = MagicMock()
        client.chat_postMessage.return_value = {"ts": "200.5"}
        client.chat_postEphemeral.return_value = {"ok": True}
        return client

    def _open_anketa(thread_ts: str):
        """Selecting a type with one active domain skips the domain step.

        The request modal opens immediately and requires Department because the domain has active child departments."""
        from core.services.payload import decode_payload, encode_payload

        client = _client()
        ack1 = MagicMock()
        metadata = encode_payload(_payload(thread_ts))
        step1_view = {
            "id": "V1",
            "callback_id": INTAKE_PATH_MODAL,
            "private_metadata": metadata,
            "state": {
                "values": {
                    INTAKE_PATH_BLOCK: {
                        INTAKE_PATH_ACTION: {"selected_option": {"value": str(path.id)}}
                    }
                }
            },
        }
        create_request.handle_intake_path_submit(ack1, {}, step1_view, client)
        anketa_view = ack1.call_args.kwargs["view"]
        return client, anketa_view, decode_payload, encode_payload

    def _submit_with_department(department: Zone, thread_ts: str) -> None:
        client, anketa_view, decode_payload, encode_payload = _open_anketa(thread_ts)

        # When shown, the Department block is genuinely required in the modal.
        blk = next(
            b for b in anketa_view["blocks"] if b.get("block_id") == CREATE_OTDEL_BLOCK
        )
        assert blk["optional"] is False

        submit_view = {
            "state": {
                "values": {
                    CREATE_ZONE_BLOCK: {
                        CREATE_ZONE_ACTION: {"selected_option": {"value": str(domain.id)}}
                    },
                    CREATE_OTDEL_BLOCK: {
                        CREATE_OTDEL_ACTION: {
                            "selected_option": {"value": str(department.id)}
                        }
                    },
                }
            },
            "private_metadata": anketa_view["private_metadata"],
        }
        create_request.handle_create_submit(MagicMock(), {}, submit_view, client)

    _submit_with_department(mail, "100.1")
    _submit_with_department(social, "100.2")

    assert captured_roles == ["mail_lead", "social_lead"]
    assert Request.objects.filter(team=team).count() == 2
    for req in Request.objects.filter(team=team):
        assert req.zone_id == domain.id  # Department selects duty; domain owns the request.


def test_mirror_event_str_contains_request_and_direction():
    team = _team()
    req = _request(team)
    mev = MirrorEvent.objects.create(
        request=req,
        direction=MirrorDirection.SOURCE_TO_INTERNAL,
        src_ts="100.5",
        dst_ts="200.5",
        src_channel_id="C_SRC",
        dst_channel_id=team.internal_channel_id,
    )
    text = str(mev)
    assert str(mev.pk) in text
    assert str(req.id) in text
    assert MirrorDirection.SOURCE_TO_INTERNAL in text


def test_duty_sync_never_overwrites_manual_roster_entries():
    """Sheet and calendar sync must never overwrite manual roster entries.

    Each upsert ignores a row owned by another source, so manual matrix edits survive
    every later synchronization.
    """
    from core.models import DutyMember, DutyRosterEntry, DutyRosterEntrySource
    from core.services.duty.gcal_sync import RosterSyncReport, _upsert_gcal_entry
    from core.services.duty.sheet_sync import SheetSyncReport, _upsert_sheet_entry

    team = _team()
    manual_member = DutyMember.objects.create(
        team=team, slack_user_id="U_MANUAL", display_name="Ручной"
    )
    sheet_member = DutyMember.objects.create(
        team=team, slack_user_id="U_SHEET", display_name="Из таблицы"
    )
    gcal_member = DutyMember.objects.create(
        team=team, slack_user_id="U_GCAL", display_name="Из GCal"
    )
    day = timezone.now().date()
    manual_entry = DutyRosterEntry.objects.create(
        team=team,
        date=day,
        role="default",
        member=manual_member,
        source=DutyRosterEntrySource.MANUAL,
    )

    _upsert_sheet_entry(team, day, "default", sheet_member, SheetSyncReport())
    _upsert_gcal_entry(team, day, "default", gcal_member, RosterSyncReport())

    manual_entry.refresh_from_db()
    assert manual_entry.member_id == manual_member.id
    assert manual_entry.source == DutyRosterEntrySource.MANUAL
