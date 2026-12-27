"""Resolution intake preserves source context and publishes one durable card."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.utils import translation

from bolt.blocks import intake_wizard, request_modal
from bolt.constants import CREATE_DETAILS_BLOCK, CREATE_DETAILS_ACTION
from bolt.handlers import create_request
from core.services.payload import encode_payload
from bolt.handlers.resolution_intake import open_draft, prepare, recall, remember


@pytest.fixture(autouse=True)
def intake_language():
    # Block builders inherit the callback's active language.
    with translation.override("en"):
        yield


def test_existing_question_is_previewed_not_copied_into_addition():
    """An existing root remains intact; the only editable field is an addition."""
    view = request_modal.build(
        [],
        "",
        "signed",
        resolution_workflow=True,
        source_question="Original question",
        source_link="https://slack.com/a",
        destination="C_TEAM",
        same_channel=True,
    )
    details = next(b for b in view["blocks"] if b.get("block_id") == CREATE_DETAILS_BLOCK)
    assert details["optional"] is True
    assert details["element"]["initial_value"] == ""
    assert "Original question" in str(view)
    assert "Discuss here" in str(view)


def test_empty_question_requires_explicit_input_and_publication_label():
    """A trigger-only root cannot become a request with a placeholder question."""
    view = request_modal.build(
        [], "", "signed", resolution_workflow=True, source_question="", destination="C_TEAM", same_channel=True
    )
    details = next(b for b in view["blocks"] if b.get("block_id") == CREATE_DETAILS_BLOCK)
    assert details["optional"] is False
    assert view["submit"]["text"] == "Publish and notify"


def test_resolution_route_choices_disclose_outcome_and_offer_fallback():
    """Authors see whether their choice creates a ticket before selecting it."""
    path = SimpleNamespace(id=1, name="Advice", description="", outcome_type="suggest")
    view = intake_wizard.build_path_step([path], "signed", resolution_workflow=True)
    options = view["blocks"][0]["element"]["options"]
    assert any(o["value"] == "unsure" for o in options)
    assert "instruction" in str(options).lower()


@pytest.mark.parametrize("count", [9, 10, 11, 12, 100, 101])
def test_resolution_keeps_topic_descriptions_and_never_replaces_a_configured_choice(count):
    paths = [
        SimpleNamespace(id=i, name=f"Topic {i}", description="Read\nthis first", outcome_type="suggest")
        for i in range(count)
    ]
    view = intake_wizard.build_path_step(paths, "signed", resolution_workflow=True)
    element = view["blocks"][0]["element"]
    assert element["type"] == ("radio_buttons" if count == 9 else "static_select")
    options = element["options"]
    assert [o["value"] for o in options if o["value"] != "unsure"] == [str(i) for i in range(min(count, 100))]
    assert any(o["value"] == "unsure" for o in options) is (count < 100)
    assert len(options) <= 100
    assert any(b["type"] == "context" for b in view["blocks"]) is (count > 100)
    option = options[0]
    assert "Read this first" in option["description"]["text"]
    assert str(option).count("Shows an instruction") == 1


def test_resolution_long_zone_name_preserves_outcome_once_and_sanitizes_the_description():
    zone = SimpleNamespace(id=1, name="n" * 75, description="Tips\n" + "x" * 100, outcome_type="mirror")
    view = intake_wizard.build_zone_step(
        SimpleNamespace(name="Help"), [zone] * 12, "signed", resolution_workflow=True
    )
    option = view["blocks"][0]["element"]["options"][0]
    assert option["text"]["text"] == zone.name
    assert "Creates a request" in option["description"]["text"]
    assert "Tips " in option["description"]["text"]
    assert len(option["description"]["text"]) <= 75


def test_private_source_is_not_automatically_quoted():
    """A private root cannot be copied into a channel with another audience."""
    client = MagicMock()
    client.conversations_info.return_value = {"channel": {"is_private": True}}
    team = SimpleNamespace(internal_channel_id="C_TEAM", trigger_prefix="~")
    payload = prepare(
        client, team, {"ts": "1.1", "channel": "C_PRIVATE", "user": "U_A", "text": "~helpdesk private secret"}
    )
    assert recall(payload)["question"] == ""
    assert recall(payload)["share_source_context"] is False
    assert "private secret" not in str(payload)


def test_back_retains_full_escaped_addition_without_metadata_truncation():
    """A long Russian addition survives Back without crowding Slack metadata."""
    addition = "Дополнение <@U_A> & " * 45
    payload = {"resolution_workflow": True, "intake_ref": remember({"question": "Root"})}
    view = {"state": {"values": {CREATE_DETAILS_BLOCK: {CREATE_DETAILS_ACTION: {"value": addition}}}}}
    draft = create_request._draft_payload_from_view(view, payload)
    assert recall(draft)["addition"].count("Дополнение") == 45
    assert "&lt;@U_A&gt;" in recall(draft)["addition"]
    assert len(encode_payload(draft)) < 1000


def test_shared_invitation_keeps_each_callers_unsubmitted_draft_private():
    """Two colleagues can open one invitation without seeing each other's draft additions."""
    payload = {"intake_ref": remember({"question": "Original", "addition": ""})}
    first = open_draft(payload, "U_FIRST")
    first_data = recall(first)
    first_data["addition"] = "Private unfinished text"
    remember(first_data, first["intake_ref"])
    second = open_draft({**first}, "U_SECOND")
    assert first["intake_ref"] != second["intake_ref"]
    assert recall(second)["addition"] == ""
    assert recall(open_draft(payload, "U_FIRST"))["addition"] == "Private unfinished text"


def test_root_from_colleague_is_verified_before_attribution():
    """Calling under another human's root preserves its author and full question."""
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [{"ts": "1.1", "user": "U_ORIGINAL", "text": "Question " * 800}]
    }
    client.conversations_info.return_value = {"channel": {"is_private": False}}
    team = SimpleNamespace(internal_channel_id="C_TEAM", trigger_prefix="~")
    payload = prepare(
        client, team, {"ts": "2.2", "thread_ts": "1.1", "channel": "C_SOURCE", "user": "U_CALLER", "text": "~helpdesk"}
    )
    assert recall(payload)["author"] == "U_ORIGINAL"
    assert recall(payload)["question"] == "Question " * 800


def test_bot_root_never_becomes_the_question_author():
    """A bot-authored or deleted root requires explicit caller-authored content."""
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [{"ts": "1.1", "user": "U_BOT", "bot_id": "B1", "text": "Secret"}]
    }
    team = SimpleNamespace(internal_channel_id="C_SOURCE", trigger_prefix="~")
    payload = prepare(
        client, team, {"ts": "2.2", "thread_ts": "1.1", "channel": "C_SOURCE", "user": "U_CALLER", "text": "~helpdesk"}
    )
    assert recall(payload)["question"] == ""
    assert recall(payload)["author"] == "U_CALLER"


@pytest.mark.django_db
def test_single_safe_request_route_opens_confirmation_immediately():
    """A lone request route is already selected; a non-ticket choice is never executed on open."""
    from core.models import Team, IntakePath
    from bolt.constants import CREATE_REQUEST_MODAL

    team = Team.objects.create(
        trigger="one",
        internal_channel_id="C_TEAM",
        created_by="test",
        resolution_workflow=True,
    )
    IntakePath.objects.create(team=team, name="Ask the team", outcome_type="mirror")
    view = _submission(team)
    body = {
        "trigger_id": "TRIGGER",
        "user": {"id": "U_CALLER"},
        "actions": [{"value": view["private_metadata"]}],
        "container": {"message_ts": "1.3"},
    }
    client = MagicMock()
    create_request.handle_create_button(MagicMock(), body, client)
    assert client.views_open.call_args.kwargs["view"]["callback_id"] == CREATE_REQUEST_MODAL
    client.chat_postMessage.assert_not_called()


@pytest.mark.django_db
def test_unsure_route_creates_team_confirmation_without_another_topic_select():
    """The fallback means the team will route it, without asking the author to pick a domain again."""
    from core.models import Team
    from bolt.constants import INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, CREATE_ZONE_BLOCK

    team = Team.objects.create(
        trigger="unsure",
        language="en",
        internal_channel_id="C_TEAM",
        created_by="test",
        resolution_workflow=True,
    )
    view = _submission(team)
    view["state"] = {"values": {INTAKE_PATH_BLOCK: {INTAKE_PATH_ACTION: {"selected_option": {"value": "unsure"}}}}}
    ack = MagicMock()
    create_request.handle_intake_path_submit(ack, {}, view, MagicMock())
    confirm = ack.call_args.kwargs["view"]
    assert all(block.get("block_id") != CREATE_ZONE_BLOCK for block in confirm["blocks"])
    assert "The team will choose" in str(confirm)


@pytest.mark.django_db
def test_resolution_blank_submit_stays_open(monkeypatch):
    """Server-side validation also rejects blank content, even without Slack validation."""
    from core.models import Team

    team = Team.objects.create(trigger="resolution", internal_channel_id="C_TEAM", created_by="test")
    team.resolution_workflow = True
    monkeypatch.setattr(create_request, "_resolve_team", lambda _: team)
    process = MagicMock()
    monkeypatch.setattr(create_request, "_process_create", process)
    ack = MagicMock()
    payload = {
        "team_id": team.id,
        "channel": "C_TEAM",
        "thread_ts": "1.1",
        "invocation_ts": "1.1",
        "author": "U_A",
        "tail": "",
        "resolution_workflow": True,
    }
    view = {
        "private_metadata": encode_payload(payload),
        "state": {"values": {CREATE_DETAILS_BLOCK: {CREATE_DETAILS_ACTION: {"value": " "}}}},
    }
    create_request.handle_create_submit(ack, {}, view, MagicMock())
    assert ack.call_args.kwargs["response_action"] == "errors"
    assert CREATE_DETAILS_BLOCK in ack.call_args.kwargs["errors"]
    process.assert_not_called()


@pytest.mark.django_db
def test_non_ticket_route_explains_result_and_allows_reselection(monkeypatch):
    """A channel recommendation must not look like a created request."""
    from core.models import Team, IntakePath, ZoneOutcomeType

    team = Team.objects.create(
        trigger="advice", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True, language="en"
    )
    path = IntakePath.objects.create(
        team=team, name="Other team", outcome_type=ZoneOutcomeType.STUB_LINK, target_channel_id="C123OTHER"
    )
    client = MagicMock()
    monkeypatch.setattr(create_request, "fetch_user_display_name", lambda *a: "Caller")
    payload = {
        "team_id": team.id,
        "channel": "C_SOURCE",
        "thread_ts": "1.1",
        "invocation_ts": "1.1",
        "prompt_ts": "1.2",
        "author": "U_A",
        "tail": "",
        "resolution_workflow": True,
    }
    create_request._send_instant_outcome(client, team, payload, path, None)
    sent = client.chat_update.call_args.kwargs
    assert "No request was created" in sent["text"]
    assert "Choose another topic" in str(sent["blocks"])


@pytest.mark.django_db
def test_missing_duty_is_an_honest_non_ticket_result(monkeypatch):
    """An unresolved roster cannot be reported as a successful duty notification."""
    from core.models import Team, IntakePath, ZoneOutcomeType

    team = Team.objects.create(
        trigger="duty", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True, language="en"
    )
    path = IntakePath.objects.create(team=team, name="Duty", outcome_type=ZoneOutcomeType.DUTY_PING)
    client = MagicMock()
    monkeypatch.setattr(create_request, "fetch_user_display_name", lambda *a: "Caller")
    payload = {
        "team_id": team.id,
        "channel": "C_SOURCE",
        "thread_ts": "1.1",
        "invocation_ts": "1.1",
        "prompt_ts": "1.2",
        "author": "U_A",
        "tail": "",
        "resolution_workflow": True,
    }
    create_request._send_instant_outcome(client, team, payload, path, None)
    assert "could not find" in client.chat_update.call_args.kwargs["text"]
    from core.dashboards import _build_wizard_preview
    preview = _build_wizard_preview(team)["wizard_paths"][0]["direct_outcome"]
    assert preview["preview_text"] == client.chat_update.call_args.kwargs["text"]
    assert not preview["notification"]
    client.chat_postMessage.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("reply", ["", "Help with this", "Help, {duty_mention}"])
def test_duty_notification_matches_preview_and_mentions_replacement(monkeypatch, reply):
    from core.dashboards import _build_wizard_preview
    from core.models import DutyMember, DutyRosterEntry, IntakePath, IntakeTemplate, Team
    from core.services.duty.roster import team_today

    team = Team.objects.create(trigger="duty", internal_channel_id="CTEAM", created_by="test",
                               resolution_workflow=True, language="en")
    template = IntakeTemplate.objects.create(team=team, key="ping", text=reply) if reply else None
    IntakePath.objects.create(team=team, name="Duty", outcome_type="duty_ping", duty_role="editor", template=template)
    first = DutyMember.objects.create(team=team, slack_user_id="UFIRST")
    replacement = DutyMember.objects.create(team=team, slack_user_id="USUBSTITUTE")
    shift = DutyRosterEntry.objects.create(team=team, date=team_today(team), role="editor", member=first)
    shift.member = replacement
    shift.save()
    client = MagicMock()
    client.chat_postMessage.return_value = {"ok": True, "ts": "2.2"}
    monkeypatch.setattr(create_request, "fetch_user_display_name", lambda *a: "Caller")
    payload = {"team_id": team.pk, "channel": "CSOURCE", "thread_ts": "1.1",
               "invocation_ts": "1.1", "prompt_ts": "1.2", "author": "U_A", "tail": "",
               "resolution_workflow": True}
    path = team.intake_paths.get()
    create_request._send_instant_outcome(client, team, payload, path, None)
    preview = _build_wizard_preview(team)["wizard_paths"][0]["direct_outcome"]
    client.chat_postMessage.assert_called_once()
    posted = client.chat_postMessage.call_args.kwargs["text"]
    assert "<@UFIRST>" not in posted and posted.count("<@USUBSTITUTE>") == 1
    assert preview["notification"] == posted
    assert preview["preview_text"] == client.chat_update.call_args.kwargs["text"]


def _creation_client():
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [
            {
                "ts": "1.1",
                "user": "U_ORIGINAL",
                "text": "Original question",
            }
        ]
    }
    client.conversations_info.return_value = {"channel": {"is_private": False}}
    return client


def _submission(team, *, same_channel=True, question="Original question", addition="Additional <@U_PING> & detail"):
    data = {"question": question, "author": "U_ORIGINAL", "share_source_context": True}
    payload = {
        "team_id": team.id,
        "destination": team.internal_channel_id,
        "channel": team.internal_channel_id if same_channel else "C_SOURCE",
        "thread_ts": "1.1",
        "invocation_ts": "1.2",
        "prompt_ts": "1.3",
        "author": "U_CALLER",
        "requested_by": "U_CALLER",
        "tail": "",
        "resolution_workflow": True,
        "intake_ref": remember(data),
    }
    return {
        "private_metadata": encode_payload(payload),
        "state": {"values": {CREATE_DETAILS_BLOCK: {CREATE_DETAILS_ACTION: {"value": addition}}}},
    }


def _stub_creation(monkeypatch):
    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *a, **kw: "U_DUTY")
    monkeypatch.setattr(create_request, "fetch_user_display_name", lambda *a, **kw: "Duty")
    monkeypatch.setattr(
        create_request, "fetch_author_profile", lambda *a, **kw: SimpleNamespace(name="Original author", department="")
    )
    monkeypatch.setattr(create_request, "notify_delivery_failure", MagicMock())


@pytest.mark.django_db(transaction=True)
def test_submit_publishes_one_shared_card_and_preserves_both_texts(monkeypatch):
    """The real submit persists original attribution, addition and one card, without another duty post."""
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="shared", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True, language="en"
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.chat_postMessage.return_value = {"ts": "2.1"}
    create_request.handle_create_submit(MagicMock(), {}, _submission(team), client)
    req = Request.objects.get(team=team)
    assert req.question_text == "Original question"
    assert req.question_addition == "Additional &lt;@U_PING&gt; &amp; detail"
    assert req.author_user_id == "U_ORIGINAL"
    assert req.requested_by_user_id == "U_CALLER"
    assert req.internal_channel_id == "C_TEAM"
    assert req.internal_thread_ts == "2.1"
    assert req.assignee_user_id == "U_DUTY"
    assert req.resolution_workflow is True
    assert req.single_channel is True
    assert client.chat_postMessage.call_count == 1
    blocks = client.chat_postMessage.call_args.kwargs["blocks"]
    assert str(blocks).count("<@U_DUTY>") == 1
    assert str(blocks).count("Additional &lt;@U_PING&gt; &amp; detail") == 1
    assert "Original question" not in str(blocks)
    client.chat_delete.assert_called_once_with(channel="C_TEAM", ts="1.3")
    client.chat_update.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_failed_card_keeps_invitation_and_does_not_report_success(monkeypatch):
    """If publishing fails, the create invitation remains usable and no success card is claimed."""
    from slack_sdk.errors import SlackApiError
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="failure", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True, language="en"
    )
    _stub_creation(monkeypatch)
    monkeypatch.setattr(create_request, "notify_delivery_failure", MagicMock())
    client = _creation_client()
    client.chat_postMessage.side_effect = SlackApiError("failed", response={"error": "not_in_channel"})
    create_request.handle_create_submit(MagicMock(), {}, _submission(team), client)
    assert not Request.objects.filter(team=team).exists()
    client.chat_delete.assert_not_called()
    client.chat_update.assert_not_called()
    assert "Failed" in client.chat_postEphemeral.call_args.kwargs["text"]


@pytest.mark.django_db(transaction=True)
def test_cross_channel_confirmation_is_saved_as_public_status(monkeypatch):
    """Only the public source-status blocks return to the author's thread."""
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="cross", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True, language="en"
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.chat_postMessage.return_value = {"ts": "2.1"}
    create_request.handle_create_submit(MagicMock(), {}, _submission(team, same_channel=False), client)
    req = Request.objects.get(team=team)
    assert req.source_status_ts == "1.3"
    assert req.single_channel is False
    assert client.chat_postMessage.call_count == 1
    assert client.chat_update.call_args.kwargs["channel"] == "C_SOURCE"
    assert client.chat_update.call_args.kwargs["blocks"] == create_request.internal_post.build_source_status(req)
    client.chat_delete.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_exact_bot_metadata_reconciles_unknown_delivery_without_resend(monkeypatch):
    """A repeat binds a positively identified original card instead of publishing again."""
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="receipt", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.chat_postMessage.side_effect = TimeoutError("delivery unknown")
    create_request.handle_create_submit(MagicMock(), {}, _submission(team), client)
    req = Request.objects.get(team=team)
    client.auth_test.return_value = {"bot_id": "B_ACTUAL", "user_id": "U_ACTUAL"}
    metadata = client.chat_postMessage.call_args.kwargs["metadata"]
    client.conversations_replies.return_value = {
        "messages": [{"ts": "2.1", "thread_ts": "1.1", "bot_id": "B_ACTUAL", "metadata": metadata}],
        "has_more": False,
    }
    from bolt.handlers import trigger_message
    from core.services.trigger_parser import ParsedTrigger

    assert (
        trigger_message._serve_trigger(
            {"ts": "3.1", "thread_ts": "1.1", "channel": "C_TEAM", "user": "U_CALLER"},
            ParsedTrigger(team.trigger, ""),
            client,
            "resolution-intake-reconcile",
        )
        is True
    )
    req.refresh_from_db()
    assert req.internal_thread_ts == "2.1"
    assert client.chat_postMessage.call_count == 1
    client.chat_delete.assert_called_once_with(channel="C_TEAM", ts="1.3")


@pytest.mark.django_db(transaction=True)
def test_unknown_publication_is_not_reclaimed_or_reposted(monkeypatch):
    """A transport timeout can follow a delivered card, so retry must not create another."""
    from datetime import timedelta
    from django.utils import timezone
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="unknown", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True
    )
    _stub_creation(monkeypatch)
    monkeypatch.setattr(create_request, "notify_delivery_failure", MagicMock())
    client = _creation_client()
    client.chat_postMessage.side_effect = TimeoutError("delivery unknown")
    view = _submission(team)
    create_request.handle_create_submit(MagicMock(), {}, view, client)
    req = Request.objects.get(team=team)
    Request.objects.filter(pk=req.pk).update(created_at=timezone.now() - timedelta(minutes=5))
    assert Request.objects.filter(pk=req.pk).exists()
    ack = MagicMock()
    create_request.handle_create_submit(ack, {}, view, client)
    assert ack.call_args.kwargs["response_action"] == "errors"
    assert client.chat_postMessage.call_count == 1
    client.chat_delete.assert_not_called()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("problem", ["other_bot", "ambiguous", "inaccessible", "receipt_db"])
def test_reconciliation_requires_one_exact_accessible_bot_card(monkeypatch, problem):
    """Neither a similar bot post nor incomplete/ambiguous Slack history authorizes a receipt."""
    from core.models import Team, Request
    from bolt.handlers import resolution_intake
    from core.services import ops_notify
    from slack_sdk.errors import SlackApiError

    team = Team.objects.create(
        trigger="check", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True
    )
    _stub_creation(monkeypatch)
    alert = MagicMock()
    monkeypatch.setattr(ops_notify, "notify_delivery_failure", alert)
    client = _creation_client()
    client.chat_postMessage.side_effect = TimeoutError("delivery unknown")
    create_request.handle_create_submit(MagicMock(), {}, _submission(team), client)
    req = Request.objects.get(team=team)
    client.auth_test.return_value = {"bot_id": "B_ACTUAL"}
    candidate = {
        "ts": "2.1",
        "thread_ts": "1.1",
        "bot_id": "B_OTHER" if problem == "other_bot" else "B_ACTUAL",
        "metadata": resolution_intake.delivery_metadata(req),
    }
    client.conversations_replies.return_value = {"messages": [candidate], "has_more": False}
    if problem == "ambiguous":
        client.conversations_replies.return_value["messages"].append({**candidate, "ts": "2.2"})
    if problem == "inaccessible":
        client.conversations_replies.side_effect = SlackApiError("denied", response={"error": "not_in_channel"})
    if problem == "receipt_db":
        from django.db import DatabaseError
        from django.db.models.query import QuerySet

        monkeypatch.setattr(QuerySet, "update", MagicMock(side_effect=DatabaseError("DB unavailable")))
    assert resolution_intake.reconcile(client, req) is False
    req.refresh_from_db()
    assert req.internal_thread_ts == ""
    assert client.chat_postMessage.call_count == 1
    alert.assert_called_once()
    client.chat_delete.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_known_post_with_failed_receipt_is_reconciled_without_resend(monkeypatch):
    """When DB persistence fails after Slack confirms a card, the next invocation binds that exact card."""
    from core.models import Team, Request
    from bolt.handlers import resolution_intake

    team = Team.objects.create(
        trigger="savefail", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.chat_postMessage.return_value = {"ts": "2.1"}
    with monkeypatch.context() as unavailable:
        unavailable.setattr(
            create_request, "_persist_internal_thread_ts", MagicMock(side_effect=RuntimeError("DB unavailable"))
        )
        create_request.handle_create_submit(MagicMock(), {}, _submission(team), client)
    req = Request.objects.get(team=team)
    assert req.internal_thread_ts == ""
    client.chat_delete.assert_not_called()
    client.auth_test.return_value = {"bot_id": "B_ACTUAL"}
    client.conversations_replies.return_value = {
        "messages": [
            {
                "ts": "2.1",
                "thread_ts": "1.1",
                "bot_id": "B_ACTUAL",
                "metadata": resolution_intake.delivery_metadata(req),
            }
        ],
        "has_more": False,
    }
    assert resolution_intake.reconcile(client, req) is True
    req.refresh_from_db()
    assert req.internal_thread_ts == "2.1"
    assert client.chat_postMessage.call_count == 1


@pytest.mark.django_db(transaction=True)
def test_root_edit_before_submit_preserves_addition_and_uses_current_root(monkeypatch):
    """A root edited while the form is open is re-read without replacing the separate addition."""
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="edited", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.conversations_replies.return_value["messages"][0]["text"] = "Edited original"
    client.chat_postMessage.return_value = {"ts": "2.1"}
    create_request.handle_create_submit(MagicMock(), {}, _submission(team), client)
    req = Request.objects.get(team=team)
    assert req.question_text == "Edited original"
    assert req.question_addition == "Additional &lt;@U_PING&gt; &amp; detail"


@pytest.mark.django_db(transaction=True)
def test_source_privacy_is_rechecked_before_cross_channel_publication(monkeypatch):
    """A source converted to private after opening the form does not leak its root to the team."""
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="privacy", internal_channel_id="C_TEAM", created_by="test", resolution_workflow=True
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.conversations_info.return_value = {"channel": {"is_private": True}}
    client.chat_postMessage.return_value = {"ts": "2.1"}
    create_request.handle_create_submit(MagicMock(), {}, _submission(team, same_channel=False), client)
    req = Request.objects.get(team=team)
    assert req.question_text == ""
    assert req.share_source_context is False
    assert req.author_user_id == "U_CALLER"
    sent = str(client.chat_postMessage.call_args.kwargs["blocks"])
    assert "Original question" not in sent
    assert "C_SOURCE" not in sent
    assert "C_SOURCE" not in str(client.chat_postMessage.call_args.kwargs["metadata"])


@pytest.mark.django_db
@pytest.mark.parametrize("changed", [{"resolution_workflow": False}, {"internal_channel_id": "C_OTHER"}])
def test_submit_refuses_changed_team_mode_or_destination(monkeypatch, changed):
    from core.models import Team

    team = Team.objects.create(
        trigger="ops", resolution_workflow=True, internal_channel_id="C_TEAM", created_by="test",
    )
    view = _submission(team)
    Team.objects.filter(pk=team.pk).update(**changed)
    process = MagicMock()
    monkeypatch.setattr(create_request, "_process_create", process)
    ack = MagicMock()
    create_request.handle_create_submit(ack, {}, view, MagicMock())
    assert CREATE_DETAILS_BLOCK in ack.call_args.kwargs["errors"]
    process.assert_not_called()


@pytest.mark.django_db
def test_preview_shows_original_author_and_destination_without_mention():
    from core.models import Team
    from core.services.payload import decode_payload

    team = Team.objects.create(
        trigger="ops", trigger_prefix="~", resolution_workflow=True, internal_channel_id="CTEAM", created_by="test",
    )
    metadata = _submission(team, same_channel=False)["private_metadata"]
    view = create_request._build_request_modal_view(team, decode_payload(metadata), metadata)
    blocks = str(view["blocks"])
    assert "~ops" in blocks and "U_ORIGINAL" in blocks
    assert "<@U_ORIGINAL>" not in blocks
    assert "CTEAM" not in blocks  # the destination can be private


@pytest.mark.django_db(transaction=True)
def test_changed_public_question_requires_confirmation_before_cross_channel_copy(monkeypatch):
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="ops", resolution_workflow=True, internal_channel_id="C_TEAM", created_by="test",
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.conversations_replies.return_value["messages"][0]["text"] = "New private detail"
    client.chat_postMessage.return_value = {"ts": "2.1"}
    create_request.handle_create_submit(MagicMock(), {}, _submission(team, same_channel=False), client)
    assert not Request.objects.filter(team=team).exists()
    client.chat_postMessage.assert_not_called()
    client.chat_postEphemeral.assert_called_once()


@pytest.mark.django_db(transaction=True)
def test_lost_source_update_never_posts_another_status(monkeypatch):
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="lost", resolution_workflow=True, internal_channel_id="C_TEAM", created_by="test",
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.chat_postMessage.return_value = {"ts": "2.1"}
    client.chat_update.side_effect = TimeoutError()
    create_request.handle_create_submit(MagicMock(), {}, _submission(team, same_channel=False), client)
    req = Request.objects.get(team=team)
    assert req.card_refresh_at and req.source_status_ts == "1.3"
    assert client.chat_postMessage.call_count == 1


@pytest.mark.django_db(transaction=True)
def test_cleanup_after_lost_prompt_delete_is_idempotent(monkeypatch):
    from slack_sdk.errors import SlackApiError

    from bolt.handlers.resolution import refresh_cards
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="delete", resolution_workflow=True, internal_channel_id="C_TEAM", created_by="test",
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.chat_postMessage.return_value = {"ts": "2.1"}
    client.chat_delete.side_effect = [TimeoutError(), SlackApiError("gone", {"error": "message_not_found"})]
    create_request.handle_create_submit(MagicMock(), {}, _submission(team), client)
    req = Request.objects.get(team=team)
    assert req.card_refresh_at and req.source_status_ts == "1.3"
    refresh_cards(client, req)
    req.refresh_from_db()
    assert not req.source_status_ts and req.card_refresh_at is None
    assert [c.kwargs["ts"] for c in client.chat_delete.call_args_list] == ["1.3", "1.3"]
    assert client.chat_postMessage.call_count == 1


@pytest.mark.django_db(transaction=True)
def test_stale_dismiss_action_cannot_remove_live_author_status(monkeypatch):
    from core.models import Team, Request

    team = Team.objects.create(
        trigger="dismiss", resolution_workflow=True, internal_channel_id="C_TEAM", created_by="test",
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.chat_postMessage.return_value = {"ts": "2.1"}
    submission = _submission(team, same_channel=False)
    create_request.handle_create_submit(MagicMock(), {}, submission, client)
    assert Request.objects.get(team=team).source_status_ts == "1.3"
    create_request.handle_cancel_button(MagicMock(), {
        "user": {"id": "U_CALLER"}, "container": {"message_ts": "1.3"},
        "actions": [{"value": submission["private_metadata"]}],
    }, client)
    client.chat_delete.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_delayed_initial_update_cannot_hide_the_author_return_button(monkeypatch):
    from django.utils import timezone

    from bolt.handlers.resolution import refresh_cards
    from core import tasks
    from core.models import Team, Request
    from core.services.resolution import link_solution

    team = Team.objects.create(
        trigger="race", resolution_workflow=True, internal_channel_id="C_TEAM", created_by="test",
    )
    _stub_creation(monkeypatch)
    client = _creation_client()
    client.chat_postMessage.return_value = {"ts": "2.1"}
    delivered = []

    def delayed_update(**kwargs):
        if not delivered:
            delivered.append("updating")
            req = Request.objects.get(team=team)
            ts = f"{timezone.now().timestamp():.6f}"
            resolved = link_solution(req, req.owner_id, ts, req.owner_id)
            refresh_cards(client, resolved)
            assert Request.objects.get(pk=req.pk).card_refresh_at is None
        if kwargs["channel"] == "C_SOURCE":
            delivered.append(str(kwargs["blocks"]))
        return {"ok": True}

    client.chat_update.side_effect = delayed_update
    create_request.handle_create_submit(MagicMock(), {}, _submission(team, same_channel=False), client)
    req = Request.objects.get(team=team)
    assert req.status == "resolved" and "return:" not in delivered[-1]
    assert req.card_refresh_at is not None
    monkeypatch.setattr(tasks, "slack_client", client)
    Request.objects.filter(pk=req.pk).update(card_refresh_at=timezone.now() - timezone.timedelta(minutes=2))
    tasks.refresh_resolution_cards_tick()
    req.refresh_from_db()
    assert req.card_refresh_at is None and "return:" in delivered[-1]
    client.chat_postMessage.assert_called_once()
