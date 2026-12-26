"""Drive the buttons rendered on actual Block Kit cards through the registered Bolt handlers."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from bolt import listeners
from bolt.blocks import internal_post
from bolt.handlers import mirror
from core.models import Request, RequestStatus, ResolutionDelivery, Team, TeamAdmin
from core.services.request_episodes import open_initial_episode

pytestmark = pytest.mark.django_db


class Slack:
    def __init__(self):
        self.actions, self.modals = {}, {}
        self.client = MagicMock()
        self.client.views_open.return_value = {"view": {"id": "VTEST", "hash": "v1"}}
        self.client.conversations_members.return_value = {"members": ["UOWNER", "U2", "UAUTHOR", "UADMIN"]}
        self.client.conversations_replies.return_value = {"messages": []}
        self.client.users_info.return_value = {"user": {"profile": {"real_name": "Owner", "title": "Ops"}}}
        listeners.register(self)

    def event(self, key):
        return lambda f: f

    def action(self, key):
        return lambda f: self.actions.update({key: f})

    def view(self, key):
        return lambda f: self.modals.update({key: f})

    def click(self, req, verb, user="UOWNER", *, source=False, value=None, channel=None, message_ts=None):
        external = source and not req.single_channel
        card = internal_post.build_source_status(req) if external else internal_post.build(req)
        elements = [e for b in card if b["type"] == "actions" for e in b["elements"]]
        entries = {
            opt["value"].split(":")[0]: (e, opt)
            for e in elements for opt in e.get("options", [e])
        }
        item, option = entries[verb]
        v = value or option["value"]
        action = {"action_id": item["action_id"], "value": v}
        if item["type"] == "overflow":
            action = {"action_id": item["action_id"], "selected_option": {"value": v}}
        body = {
            "trigger_id": "trigger", "actions": [action], "user": {"id": user},
            "channel": {"id": channel or (req.source_channel_id if external else req.team_channel_id)},
            "message": {"ts": message_ts or (req.source_status_ts if external else req.internal_thread_ts)},
        }
        self.client.views_open.reset_mock()
        self.client.views_update.reset_mock()
        ack = MagicMock()
        assert item["action_id"] in self.actions, "The card action must be wired in Bolt"
        self.actions[item["action_id"]](ack=ack, body=body, client=self.client)
        assert ack.call_count == 1
        if self.client.views_update.called:
            return self.client.views_update.call_args.kwargs["view"]
        if self.client.views_open.called:
            return self.client.views_open.call_args.kwargs["view"]
        return None

    def submit(self, view, values, user="UOWNER", key="VTEST"):
        ack = MagicMock()
        submitted = {**view, "id": key, "state": {"values": values}}
        self.modals[view["callback_id"]](
            ack=ack, body={"user": {"id": user}}, view=submitted, client=self.client
        )
        assert ack.call_count == 1
        return ack.call_args.kwargs


@pytest.fixture
def slack():
    return Slack()


@pytest.fixture
def req():
    team = Team.objects.create(
        trigger="ops", internal_channel_id="COPS", created_by="UADMIN", language="ru",
        resolution_workflow=True, sla_normal_hours=3,
    )
    r = Request.objects.create(
        team=team, single_channel=True, resolution_workflow=True, source_channel_id="COPS",
        internal_channel_id="COPS", source_root_ts="1700000000.000001",
        source_invocation_ts="1700000000.000001", internal_thread_ts="1700000010.000001",
        author_user_id="UAUTHOR", requested_by_user_id="UHELPER", duty_user_id="UOWNER",
        assignee_user_id="UOWNER", question_text="Question", last_activity_at=timezone.now(),
        sla_deadline=timezone.now() - timedelta(hours=1), sla_breach_notified_at=timezone.now(),
    )
    started = timezone.now() - timedelta(hours=5)
    Request.objects.filter(pk=r.pk).update(created_at=started)
    r.refresh_from_db()
    open_initial_episode(r)
    r.episodes.update(started_at=started)
    return r


def reply(req, user="UOWNER", minutes=2):
    return {
        "channel": req.source_channel_id, "channel_type": "channel",
        "user": user, "thread_ts": req.source_root_ts,
        "ts": f"{(timezone.now() - timedelta(minutes=minutes)).timestamp():.6f}",
        "text": "Fixed in today's release",
    }


def selected(value):
    return {"selected_option": {"value": value}}


def test_native_progress_does_not_resolve_or_forward(req, slack):
    """An assignee's 'checking' is a first reply, never a solution by itself."""
    original_deadline = req.sla_deadline
    mirror.handle_possible_mirror(reply(req, user="U2"), slack.client)
    req.refresh_from_db()
    assert req.answered_at is None
    mirror.handle_possible_mirror(reply(req, minutes=180), slack.client)
    req.refresh_from_db()
    assert req.status == "open" and not req.resolved_at
    assert req.answered_by_user_id == "UOWNER"
    assert 7199 <= req.first_response_seconds <= 7201
    assert req.sla_deadline == original_deadline
    assert not slack.client.chat_postMessage.called


@pytest.mark.parametrize("user,channel,ts", [
    ("U2", "COPS", None), ("UOWNER", "COTHER", None), ("UOWNER", "COPS", "999.0")
])
def test_reject_other_user_channel_or_card(req, slack, user, channel, ts):
    """A copied action from a different card cannot confer permission."""
    assert slack.click(req, "link", user, channel=channel, message_ts=ts) is None
    assert not slack.client.conversations_replies.called
    req.refresh_from_db()
    assert req.status == "open"


def test_shared_choice_marks_only_a_real_reply_and_reopen_is_author_only(req, slack):
    """A late mark preserves breach and original message time. Reopen does not replay the old answer."""
    msg = reply(req, minutes=120)
    slack.client.conversations_replies.return_value = {"messages": [
        {"user": "UAUTHOR", "ts": req.source_root_ts, "text": "root"}, msg,
        {**msg, "ts": "1777777777.000008", "bot_id": "B1", "text": "bot post"},
    ]}
    deadline = req.sla_deadline
    breach = req.sla_breach_notified_at
    view = slack.click(req, "link")
    assert msg["text"] in str(view)
    assert "bot post" not in str(view)
    values = {"solution": {"message": selected(msg["ts"])}}
    slack.submit(view, values, user="U2", key="VOTHER")
    req.refresh_from_db()
    assert req.status == "open"
    before = timezone.now()
    slack.submit(view, values)
    req.refresh_from_db()
    assert req.status == RequestStatus.RESOLVED
    assert req.resolved_at >= before > req.answered_at
    assert req.answered_at < deadline
    assert req.resolution_ts == msg["ts"]
    assert req.resolved_by_user_id == "UOWNER"
    assert not slack.client.chat_postMessage.called
    assert msg["ts"].replace(".", "") in str(slack.client.chat_update.call_args.kwargs["blocks"])
    for user in ["U2", "UOWNER", "UHELPER"]:
        slack.click(req, "return", user, source=True)
        req.refresh_from_db()
        assert req.status == "resolved"
    slack.click(req, "return", "UAUTHOR", source=True)
    slack.click(req, "return", "UAUTHOR", source=True)
    req.refresh_from_db()
    assert req.status == "open" and req.sla_deadline > before
    assert not req.answered_at and not req.resolved_at and not req.sla_breach_notified_at
    first, second = list(req.episodes.all())
    assert first.sla_deadline == deadline and first.breach_notified_at == breach
    assert first.end_reason == "resolved" and first.ended_by_user_id == "UOWNER"
    assert first.resolution_ts == msg["ts"]
    assert second.actor_user_id == "UAUTHOR" and second.seq == req.work_period == 2
    slack.submit(view, values, key="VSTALE")
    req.refresh_from_db()
    assert req.status == RequestStatus.OPEN


def test_transferring_requires_acceptance_and_revokes_old_form(req, slack):
    """The old assignee stays responsible until the named colleague accepts."""
    deadline = req.sla_deadline
    pending = slack.click(req, "cancel")
    view = slack.click(req, "handover")
    slack.submit(view, {"assignee": {"user": {"selected_user": "U2"}}})
    req.refresh_from_db()
    assert req.owner_id == "UOWNER" and req.replacement_user_id == "U2"
    slack.click(req, "accept", "UAUTHOR")
    req.refresh_from_db()
    assert req.owner_id == "UOWNER"
    slack.click(req, "accept", "U2")
    req.refresh_from_db()
    assert req.owner_id == "U2" and not req.replacement_user_id
    assert req.duty_user_id == "UOWNER"
    assert req.handovers.get().previous_user_id == "UOWNER"
    slack.submit(pending, {"reason": {"choice": selected("duplicate")}}, key="VOLD")
    req.refresh_from_db()
    assert req.status == "open" and req.sla_deadline == deadline
    cancel = slack.click(req, "cancel", "U2")
    slack.submit(cancel, {"reason": {"choice": selected("withdrawn")}}, user="U2", key="VCAN")
    req.refresh_from_db()
    assert req.status == RequestStatus.CLOSED and req.cancellation_reason == "withdrawn"
    assert not req.resolved_at and req.episodes.get().end_reason == "withdrawn"


def test_missing_owner_not_a_free_for_all(req, slack):
    """A coordinator or active on-call team member can take a vacant request."""
    req.assignee_user_id = req.duty_user_id = ""
    req.save()
    TeamAdmin.objects.create(team=req.team, slack_user_id="UADMIN")
    assert "<@UADMIN>" in str(internal_post.build(req, notify_duty=True))
    slack.click(req, "accept", "U2")
    req.refresh_from_db()
    assert req.owner_id == ""
    slack.click(req, "accept", "UADMIN")
    req.refresh_from_db()
    assert req.owner_id == "UADMIN"


def test_wait_for_partner_preserves_deadline(req, slack):
    """The promised follow-up date is independent of the deadline."""
    deadline = req.sla_deadline
    date = (timezone.now() + timedelta(days=5)).date()
    view = slack.click(req, "wait")
    slack.submit(
        view, {"waiting": {"choice": selected("partner")}, "next": {"date": {"selected_date": date.isoformat()}}}
    )
    req.refresh_from_db()
    assert req.waiting_for == "partner" and req.next_update_on == date
    assert req.status == "open" and req.sla_deadline == deadline and not req.answered_at
    assert date.isoformat() in str(slack.client.chat_update.call_args.kwargs)


@pytest.fixture
def cross(req, slack):
    req.single_channel = False
    req.source_channel_id = "CPUBLIC"
    req.source_status_ts = "1700000003.000001"
    req.last_activity_at = req.created_at
    req.save()
    slack.client.chat_postMessage.return_value = {"ok": True, "ts": reply(req)["ts"]}
    return req


def compose(*file_ids, progress=False, anonymous=False):
    key = "clarify" if progress else "answer"
    return {
        f"{key}_text_block": {f"{key}_text_input": {"value": "Готово <!channel>"}},
        "answer_anon_block": {"answer_anon_checkbox": {"selected_options": [{"value": "anon"}] if anonymous else []}},
        f"{key}_files_block": {f"{key}_files_checkbox": {"selected_options": [{"value": f} for f in file_ids]}},
    }


def test_two_channels_delivery_no_duplicate_and_author_can_return_without_access(cross, slack):
    req = cross
    assert slack.click(req, "send", "U2") is None
    view = slack.click(req, "send")
    assert view and "rich_text_input" in str(view)
    slack.submit(view, compose(anonymous=True))
    slack.submit(view, compose(anonymous=True))
    req.refresh_from_db()
    assert req.status == "resolved" and req.resolution_ts == slack.client.chat_postMessage.return_value["ts"]
    slack.client.chat_postMessage.assert_called_once()
    post = slack.client.chat_postMessage.call_args.kwargs
    assert (post["channel"], post["thread_ts"]) == (req.source_channel_id, req.source_root_ts)
    assert "UOWNER" not in str(post) and "<!channel>" not in str(post) and "Готово" in post["text"]
    assert {c.kwargs["ts"] for c in slack.client.chat_update.call_args_list} == {
        req.source_status_ts, req.internal_thread_ts,
    }
    slack.client.conversations_members.return_value = {"members": ["UOWNER"]}
    slack.click(req, "return", "UAUTHOR", source=True, message_ts=req.source_root_ts)
    req.refresh_from_db()
    assert req.status == "resolved"
    slack.click(req, "return", "UAUTHOR", source=True)
    req.refresh_from_db()
    assert req.status == "open" and req.work_period == 2


def test_two_channels_progress_and_author_reply_preserve_deadline(cross, slack):
    req = cross
    deadline = req.sla_deadline
    view = slack.click(req, "progress")
    assert view and "clarify_text_input" in str(view)
    slack.submit(view, {**compose(progress=True), "waiting": {"choice": selected("author")}})
    req.refresh_from_db()
    assert req.answered_at and req.waiting_for == "author"
    assert req.status == "open" and req.sla_deadline == deadline
    first = req.answered_at
    with patch.object(mirror, "mirror_message_to_internal") as deliver:
        mirror.handle_possible_mirror(reply(req, user="UAUTHOR", minutes=1), slack.client)
        mirror.handle_possible_mirror(reply(req, minutes=1), slack.client)
        assert deliver.call_count == 2
    req.refresh_from_db()
    assert not req.waiting_for and req.sla_deadline == deadline and req.answered_at == first


def test_cannot_send_unlisted_or_removed_images(cross, slack):
    view = slack.click(cross, "send")
    assert view
    assert slack.submit(view, compose("FOTHER"))["response_action"] == "errors"
    slack.client.chat_postMessage.assert_not_called()
    offer_images(slack, "FONE")
    view = slack.click(cross, "send")
    assert "FONE" in str(view)
    offer_images(slack)
    slack.submit(view, compose("FONE"), key="VCHANGED")
    slack.client.chat_postMessage.assert_not_called()
    slack.client.files_upload_v2.assert_not_called()


def offer_images(slack, *ids):
    slack.client.conversations_replies.return_value = {"messages": [{
        "user": "UOWNER", "ts": "1700000011.000001", "files": [
            {"id": key, "name": key + ".png", "mimetype": "image/png", "url_private": "https://files.slack.com/" + key}
            for key in ids
        ],
    }]}


def test_failed_image_remains_open_retry_only_missing_image(cross, slack):
    req = cross
    offer_images(slack, "FONE", "FTWO")
    view = slack.click(req, "send")
    assert view and "FTWO" in str(view)
    cancel = slack.click(req, "cancel")
    slack.client.files_upload_v2.side_effect = [{"files": [{"id": "FNEW1"}]}, {"files": [{"id": "FNEW2"}]}]
    with patch("core.services.mirror_files._download_slack_file", side_effect=[b"1", TimeoutError(), b"2"]):
        slack.submit(view, compose("FONE", "FTWO"))
        req.refresh_from_db()
        assert req.status == "open" and req.answered_at
        assert req.delivery.remaining_file_ids == ["FTWO"] and not req.delivery.uncertain
        slack.submit(cancel, {"reason": {"choice": selected("duplicate")}}, key="VCANCEL")
        req.refresh_from_db()
        assert req.status == "open"
        retry = slack.click(req, "send")
        assert retry and "rich_text_input" not in str(retry) and "FTWO" in str(retry)
        slack.submit(retry, {}, key="VRETRY")
        slack.submit(retry, {}, key="VRETRY")
    req.refresh_from_db()
    assert req.status == "resolved"
    assert [c.kwargs["filename"] for c in slack.client.files_upload_v2.call_args_list] == ["FONE.png", "FTWO.png"]
    slack.client.chat_postMessage.assert_called_once()


@pytest.mark.parametrize("response", [TimeoutError(), {"ok": True}])
def test_unconfirmed_text_check_receipt_without_reposting(cross, slack, response):
    req = cross
    view = slack.click(req, "send")
    assert view
    slack.client.chat_postMessage.side_effect = [response]
    slack.submit(view, compose())
    req.refresh_from_db()
    assert req.status == "open" and req.delivery.uncertain and not req.resolved_at
    sent_metadata = slack.client.chat_postMessage.call_args.kwargs["metadata"]
    slack.client.auth_test.return_value = {"bot_id": "BSELF", "user_id": "UBOT"}
    msg = {**reply(req, user="UBOT"), "metadata": sent_metadata, "bot_id": "BOTHER", "user": "UOTHER"}
    slack.client.conversations_replies.return_value = {"messages": [msg]}
    check = slack.click(req, "send")
    assert check and "rich_text_input" not in str(check)
    slack.submit(check, {}, key="VCHECK")
    req.refresh_from_db()
    assert req.status == "open"
    slack.client.conversations_replies.return_value = {"messages": [{**msg, "bot_id": "BSELF", "user": "UBOT"}]}
    slack.submit(slack.click(req, "send"), {}, key="VCHECK2")
    req.refresh_from_db()
    assert req.status == "resolved" and req.resolution_ts == msg["ts"]
    slack.client.chat_postMessage.assert_called_once()


def test_member_lost_access_after_open_and_bot_refuses_to_post(cross, slack):
    view = slack.click(cross, "send")
    assert view
    slack.client.conversations_members.return_value = {"members": ["UAUTHOR"]}
    slack.submit(view, compose())
    slack.client.chat_postMessage.assert_not_called()
    cross.refresh_from_db()
    assert cross.status == "open"


def test_membership_checked_before_reading_replies_or_attachments(req, slack):
    slack.client.conversations_members.return_value = {"members": ["U2"]}
    view = slack.click(req, "link")
    slack.client.conversations_replies.assert_not_called()
    assert "submit" not in view and "загруз" not in str(view).lower()


def test_reply_picker_separates_repeated_text_and_excludes_future_replies(req, slack):
    messages = [reply(req, minutes=i) for i in (4, 3, -60)]
    slack.client.conversations_replies.return_value = {"messages": messages}
    view = slack.click(req, "link")
    field = next(b for b in view["blocks"] if b.get("block_id") == "solution")
    options = field["element"]["options"]
    assert [o["value"] for o in options] == [messages[1]["ts"], messages[0]["ts"]]
    assert len({o["text"]["text"] for o in options}) == 2


def test_successful_send_can_finish_after_worker_stops_before_recording_solution(cross, slack):
    from core.services import resolution

    req = cross
    receipt = resolution.reserve_send(req, "UOWNER", [], solution=True, waiting_for="", next_update=None)
    resolution.confirm_text(req, receipt, reply(req)["ts"])
    ResolutionDelivery.objects.filter(pk=receipt.pk).update(claimed_at=timezone.now() - timedelta(minutes=12))
    view = slack.click(req, "send")
    slack.submit(view, {})
    req.refresh_from_db()
    assert req.status == "resolved" and req.resolution_ts == receipt.message_ts
    slack.client.chat_postMessage.assert_not_called()
    assert not ResolutionDelivery.objects.filter(pk=receipt.pk).exists()


@pytest.mark.parametrize("state", ["", "partner"])
def test_progress_message_preserves_waiting_choice_by_default(cross, slack, state):
    cross.waiting_for = state
    cross.save(update_fields=["waiting_for"])
    view = slack.click(cross, "progress")
    status = next(b["element"] for b in view["blocks"] if b.get("block_id") == "waiting")
    assert status["initial_option"]["value"] == (state or "working")


def test_unconfirmed_upload_does_not_offer_a_second_send(cross, slack):
    offer_images(slack, "FONE")
    original = slack.click(cross, "send")
    slack.client.files_upload_v2.side_effect = TimeoutError()
    with patch("core.services.mirror_files._download_slack_file", return_value=b"picture"):
        slack.submit(original, compose("FONE"))
        cross.refresh_from_db()
        assert cross.status == "open" and cross.delivery.uncertain and cross.delivery.message_ts
        assert "submit" not in slack.click(cross, "send")
        slack.submit(original, compose("FONE"), key="VOLD")
    slack.client.files_upload_v2.assert_called_once()
    slack.client.chat_postMessage.assert_called_once()


def test_late_initial_episode_cannot_reopen_history(req):
    from core.services.resolution import cancel

    cancel(req, "UOWNER", "duplicate")
    open_initial_episode(req)
    assert req.episodes.count() == 1 and req.episodes.get().ended_at is not None


@pytest.mark.parametrize("info", [{"channel": {"is_private": True}}, {}, TimeoutError()])
def test_root_edit_cannot_copy_text_after_source_becomes_private(cross, slack, info):
    from bolt.handlers.edits import handle_message_changed

    cross.share_source_context = True
    cross.save(update_fields=["share_source_context"])
    slack.client.conversations_info.side_effect = [info]
    handle_message_changed({
        "channel": cross.source_channel_id,
        "message": {"ts": cross.source_root_ts, "text": "sensitive", "user": "UAUTHOR"},
    }, slack.client)
    cross.refresh_from_db()
    assert cross.question_text == "Question"
    slack.client.chat_update.assert_not_called()
