"""Common thread, delivery and timekeeping in the opt-in resolution workflow."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone, translation

from bolt.blocks import internal_post
from bolt.constants import CLARIFY_REQUEST_BUTTON
from bolt.handlers import answer
from core import tasks
from core.models import Request, RequestStatus, Team
from core.services.request_episodes import open_initial_episode

pytestmark = pytest.mark.django_db


@pytest.fixture
def ticket():
    team = Team.objects.create(
        trigger="ops", internal_channel_id="COPS", created_by="UADMIN",
        language="ru", auto_close_hours=120, auto_close_clarify_hours=24,
    )
    req = Request(
        team=team, single_channel=True, source_channel_id="COPS",
        source_root_ts="1700000000.000001", source_invocation_ts="1700000000.000001",
        internal_thread_ts="1700000001.000001", author_user_id="UAUTHOR",
        duty_user_id="UOWNER", question_text="Original message",
        sla_deadline=timezone.now() + timedelta(hours=4), last_activity_at=timezone.now(),
    )
    req.resolution_workflow = True
    req.assignee_user_id = "UOWNER"
    req.internal_channel_id = "COPS"
    req.save()
    open_initial_episode(req)
    return req


def buttons(blocks):
    return [item for block in blocks if block["type"] == "actions" for item in block["elements"]]


def test_shared_card_native_replies_only(ticket):
    """In a common thread writing a reply must never open a second composer."""
    ticket.question_addition = "A detail from the form"
    with translation.override("ru"):
        blocks = internal_post.build(ticket)
    items = buttons(blocks)
    assert not any(item["action_id"] == CLARIFY_REQUEST_BUTTON for item in items)
    assert [item["text"]["text"] for item in items if item.get("style") == "primary"] == ["Решено"]
    assert str(blocks).count(ticket.question_addition) == 1
    assert ticket.question_text not in str(blocks)
    assert "<@UOWNER>" not in str(blocks)
    assert str(internal_post.build(ticket, notify_duty=True)).count("<@UOWNER>") == 1


def test_two_channels_need_explicit_delivery(ticket):
    """Cross-channel teammates still need a question and a final delivery action."""
    ticket.single_channel = False
    ticket.source_channel_id = "CPUBLIC"
    with translation.override("ru"):
        items = buttons(internal_post.build(ticket))
    labels = [item["text"]["text"] for item in items if item["type"] == "button"]
    assert "Уточнить у автора" in labels
    assert "Отправить решение" in labels
    assert "Решено" not in labels


def test_old_card_cannot_grant_resolution_to_channel_member(ticket):
    """A previously rendered 'answered' action cannot bypass the new authority check."""
    body = {
        "actions": [{"value": str(ticket.pk)}], "user": {"id": "UOTHER"},
        "channel": {"id": "COPS"}, "message": {"ts": ticket.internal_thread_ts},
    }
    with patch.object(answer, "_user_in_internal_channel", return_value=True):
        answer.handle_mark_answered_button(MagicMock(), body, MagicMock())
    ticket.refresh_from_db()
    assert ticket.status == RequestStatus.OPEN
    assert ticket.answered_at is None


@pytest.mark.parametrize("clarified", [True, False])
def test_five_idle_days_remind_but_do_not_archive(ticket, clarified):
    """Unanswered and waiting requests used to disappear after the idle timeout."""
    before = timezone.now() - timedelta(hours=121)
    ticket.last_activity_at = before
    ticket.last_clarify_at = before if clarified else None
    ticket.save()
    with patch.object(tasks, "slack_client") as client:
        tasks.auto_close_tick()
        tasks.auto_close_tick()
        ticket.refresh_from_db()
        assert ticket.status == RequestStatus.OPEN
        assert not ticket.closed_at
        assert ticket.last_activity_at == before
        assert client.chat_postMessage.call_count == 1
        msg = client.chat_postMessage.call_args.kwargs
        assert (msg["channel"], msg["thread_ts"]) == ("COPS", ticket.source_root_ts)
        assert "<@UOWNER>" in msg["text"]
        assert str(ticket.pk) in msg["text"]


def test_shared_stale_clarification_does_not_repeat_a_file_or_lose_the_draft(ticket):
    """Old open modals must keep draft text visible, with no send or re-upload."""
    from bolt.constants import CLARIFY_FILES_ACTION, CLARIFY_FILES_BLOCK, CLARIFY_TEXT_ACTION, CLARIFY_TEXT_BLOCK
    from core.services.payload import encode_payload

    client = MagicMock()
    ack = MagicMock()
    view = {
        "id": "VOK", "private_metadata": encode_payload({"request_id": ticket.pk}),
        "state": {"values": {
            CLARIFY_TEXT_BLOCK: {CLARIFY_TEXT_ACTION: {"value": "Progress"}},
            CLARIFY_FILES_BLOCK: {CLARIFY_FILES_ACTION: {"selected_options": [{"value": "F1"}]}},
        }},
    }
    with patch.object(answer, "_user_in_internal_channel", return_value=True), patch.object(
        answer, "fetch_author_profile", return_value=MagicMock(name="Owner")
    ) as profile:
        profile.return_value.name = "Owner"
        answer.handle_clarify_submit(ack, {"user": {"id": "UOWNER"}}, view, client)
    assert not client.chat_postMessage.called
    assert not client.files_upload_v2.called
    assert ack.call_args.kwargs["response_action"] == "errors"
    assert CLARIFY_TEXT_BLOCK in ack.call_args.kwargs["errors"]


def test_sla_targets_root_once_even_after_a_first_reply(ticket):
    """The assignee's reply does not stop the clock, and the card is not a thread root."""
    ticket.answered_at = timezone.now() - timedelta(hours=5)
    ticket.sla_deadline = timezone.now() - timedelta(hours=2)
    ticket.save()
    with (
        patch.object(tasks, "is_sla_breach_effective", return_value=True),
        patch.object(tasks, "slack_client") as client,
    ):
        tasks.sla_tick()
        tasks.sla_tick()
        assert client.chat_postMessage.call_count == 1
        msg = client.chat_postMessage.call_args.kwargs
        assert msg["thread_ts"] == ticket.source_root_ts
        assert "решен" in msg["text"].lower()


def test_archiving_a_solution_does_not_wake_the_author(ticket):
    """Archiving is housekeeping. Keep the existing card and link without another Slack post."""
    ticket.status = "resolved"
    ticket.resolved_at = timezone.now() - timedelta(days=6)
    ticket.last_activity_at = ticket.resolved_at
    ticket.resolution_ts = "1700001234.000001"
    ticket.save()
    with patch.object(tasks, "slack_client") as client:
        tasks.auto_close_tick()
    ticket.refresh_from_db()
    assert ticket.status == RequestStatus.CLOSED
    assert ticket.resolved_at
    assert not client.chat_postMessage.called
    assert "p1700001234000001" in str(internal_post.build(ticket))


def test_retention_removes_resolution_details_and_actor_ids_but_keeps_numbers(ticket):
    """A form-only question may have no stored source text, so filtering by question_text misses PII."""
    ticket.status = "closed"
    ticket.closed_at = timezone.now() - timedelta(days=101)
    ticket.question_text = ""
    ticket.question_addition = "Private text"
    ticket.requested_by_user_id = "UHELPER"
    ticket.resolved_by_user_id = "UOWNER"
    ticket.save()
    ticket.episodes.update(ended_by_user_id="UOWNER")
    with patch.object(tasks, "get_retention_days", return_value=90):
        tasks.retention_tick()
    ticket.refresh_from_db()
    assert not ticket.question_addition
    assert not ticket.assignee_user_id
    assert not ticket.author_user_id
    assert not ticket.requested_by_user_id
    assert not ticket.resolved_by_user_id
    assert not ticket.episodes.get().ended_by_user_id


def test_unconfirmed_initial_card_never_notifies_whole_channel(ticket):
    ticket.internal_thread_ts = ""
    ticket.last_activity_at = timezone.now() - timedelta(days=6)
    ticket.sla_deadline = timezone.now() - timedelta(days=2)
    ticket.save()
    with (
        patch.object(tasks, "is_sla_breach_effective", return_value=True),
        patch.object(tasks, "slack_client") as client,
    ):
        tasks.sla_tick()
        tasks.auto_close_tick()
        client.chat_postMessage.assert_not_called()
    ticket.refresh_from_db()
    assert not ticket.sla_breach_notified_at and not ticket.idle_reminded_at


def test_refresh_is_durable_after_commit_and_renders_latest_version_only(ticket):
    """A crash or lost response cannot strand an obsolete 'Return to work' button."""
    from bolt.handlers.resolution import refresh_cards
    from core.services import resolution

    stale = resolution.progress(ticket, "UOWNER", "partner", None)
    current = resolution.link_solution(stale, "UOWNER", f"{timezone.now().timestamp():.6f}", "UOWNER")
    current.refresh_from_db()
    assert current.card_refresh_at
    with patch.object(tasks, "slack_client") as client:
        client.chat_update.side_effect = TimeoutError()
        with patch("bolt.handlers.resolution.notify_delivery_failure"):
            refresh_cards(client, stale)
        client.chat_update.side_effect = None
        Request.objects.filter(pk=ticket.pk).update(card_refresh_at=timezone.now() - timedelta(minutes=2))
        tasks.refresh_resolution_cards_tick()
        tasks.refresh_resolution_cards_tick()
        assert client.chat_update.call_count == 2
        for call in client.chat_update.call_args_list:
            assert call.kwargs["ts"] == ticket.internal_thread_ts
            assert "Вернуть в работу" in str(call.kwargs["blocks"])
        client.chat_postMessage.assert_not_called()
    ticket.refresh_from_db()
    assert ticket.card_refresh_at is None


def test_idle_reminder_without_eligible_recipient_alerts_operations_once(ticket):
    ticket.assignee_user_id = ticket.duty_user_id = ""
    ticket.last_activity_at = timezone.now() - timedelta(days=6)
    ticket.save()
    with (
        patch.object(tasks, "slack_client") as client,
        patch("core.services.ops_notify.notify_delivery_failure") as alert,
    ):
        tasks.auto_close_tick()
        tasks.auto_close_tick()
        client.chat_postMessage.assert_not_called()
        alert.assert_called_once()


def test_resolution_deadline_does_not_age_into_a_wrong_relative_date(ticket):
    with translation.override("ru"):
        card = str(internal_post.build(ticket)).lower()
    assert "сегодня" not in card and "завтра" not in card
    assert "utc" in card
