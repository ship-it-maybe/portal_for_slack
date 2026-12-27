"""Public route forms, employee preview and the corresponding Slack action."""

from unittest.mock import MagicMock

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.translation import override

from bolt.constants import INTAKE_PATH_ACTION, INTAKE_PATH_BLOCK
from bolt.handlers import create_request
from core.dashboards import _build_wizard_preview
from core.models import DutyMember, DutyRosterEntry, IntakePath, IntakeTemplate, Request, Team, Zone
from core.services.duty.roster import team_today
from core.services.payload import encode_payload

pytestmark = pytest.mark.django_db


@pytest.fixture(params=[False, True])
def team(request, monkeypatch):
    monkeypatch.setattr(create_request, "fetch_user_display_name", lambda *args: "Sam")
    with override("en"):
        yield Team.objects.create(
            trigger="routes", internal_channel_id="C012345", resolution_workflow=request.param, language="en",
        )


@pytest.mark.parametrize("channel", ["https://example.org/docs", "help-desk"])
def test_channel_error_appears_once_and_keeps_the_input(team, admin_client, channel):
    url = reverse("admin:intake_tree_add_path") + f"?team={team.pk}"
    response = admin_client.post(url, {
        "team": team.pk, "routing_mode": "direct", "name": "Other channel",
        "outcome_type": "stub_link", "target_channel_id": channel, "show_errors": "inline",
    }, HTTP_ACCEPT_LANGUAGE="en")
    assert response.status_code == 200
    html = response.content.decode()
    assert f'value="{channel}"' in html
    assert html.count("Enter a Slack channel ID such as C0123ABCDEF.") == 1
    assert not IntakePath.objects.exists()


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("channel,body", [
    ("", "Go to {channel_link}"), ("C123", "Elsewhere"), ("https://help", ""), ("help-desk", ""),
])
def test_channel_action_requires_a_visible_destination(team, admin_client, direct, channel, body):
    data = {"name": "Send here", "outcome_type": "stub_link", "target_channel_id": channel, "new_template_text": body}
    if direct:
        url = reverse("admin:intake_tree_add_path")
        data.update(team=team.pk, routing_mode="direct")
    else:
        path = IntakePath.objects.create(team=team, name="Office")
        url = reverse("admin:intake_tree_add_zone", args=[path.pk])
    assert admin_client.post(url, data).status_code == 302
    assert not IntakePath.objects.filter(name="Send here").exists()
    assert not Zone.objects.filter(name="Send here").exists()
    assert not IntakeTemplate.objects.exists()


@pytest.mark.parametrize("direct", [False, True])
def test_shared_template_cannot_hide_another_actions_link(team, admin_client, direct):
    template = IntakeTemplate.objects.create(team=team, key="channel", text="Ask {channel_link}")
    kind = IntakePath if direct else Zone
    route = kind.objects.create(
        team=team, name="Channel", outcome_type="stub_link", target_channel_id="C123", template=template,
    )
    IntakePath.objects.create(
        team=team, name="Advice", outcome_type="suggest", template=template, target_channel_id="C123",
    )
    url = reverse("admin:intake_tree_edit_template", args=[template.pk])
    admin_client.post(url, {"text": "New answer"})
    template.refresh_from_db()
    assert template.text == "Ask {channel_link}"
    route.is_active = False
    route.save(update_fields=["is_active"])
    admin_client.post(url, {"text": "New answer"})
    template.refresh_from_db()
    assert template.text == "New answer"
    route.refresh_from_db()
    route.is_active = True
    with pytest.raises(ValidationError):
        route.full_clean()


def _submit(team, path, client):
    payload = {
        "team_id": team.pk, "author": "U_SOURCE", "channel": "C_SOURCE", "invocation_ts": "1.1",
        "thread_ts": "1.0", "prompt_ts": "1.2", "resolution_workflow": team.resolution_workflow,
        "destination": team.internal_channel_id,
    }
    value = {"selected_option": {"value": str(path.pk)}}
    view = {
        "private_metadata": encode_payload(payload), "id": "V1",
        "state": {"values": {INTAKE_PATH_BLOCK: {INTAKE_PATH_ACTION: value}}},
    }
    create_request.handle_intake_path_submit(MagicMock(), {}, view, client)


@pytest.mark.parametrize("template", ["", "Ask {channel_link}", "Legacy missing variable"])
def test_ready_channel_matches_preview_with_a_visible_link_even_for_an_old_template(team, template):
    path = IntakePath.objects.create(
        team=team, name="Link", outcome_type="stub_link", target_channel_id="C123",
        template=IntakeTemplate.objects.create(team=team, key="link", text=template) if template else None,
    )
    preview = _build_wizard_preview(team)["wizard_paths"][0]["direct_outcome"]
    client = MagicMock()
    _submit(team, path, client)
    assert "<#C123>" in client.chat_update.call_args.kwargs["text"] == preview["preview_text"]
    client.chat_postMessage.assert_not_called()
    assert not Request.objects.exists()


@pytest.mark.parametrize("text", [
    "Help", "Help <@UOLD> <!channel>", "Help {duty_mention}", "{duty_mention} Help {duty_mention}",
])
def test_one_real_duty_notification_per_submission_matches_preview(team, text):
    path = IntakePath.objects.create(
        team=team, name="Duty", outcome_type="duty_ping", duty_role="editor",
        template=IntakeTemplate.objects.create(team=team, key="ask", text=text),
    )
    member = DutyMember.objects.create(team=team, slack_user_id="U123")
    DutyRosterEntry.objects.create(team=team, date=team_today(team), role="editor", member=member)
    preview = _build_wizard_preview(team)["wizard_paths"][0]["direct_outcome"]
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "2.2"}
    for _ in range(2):
        _submit(team, path, client)
    client.chat_postMessage.assert_called_once()
    sent = client.chat_postMessage.call_args.kwargs
    assert (sent["channel"], sent["thread_ts"]) == ("C_SOURCE", "1.0")
    assert sent["text"] == preview["notification"]
    assert sent["text"].count("<@U123>") == 1
    assert "<@UOLD>" not in sent["text"] and "<!channel>" not in sent["text"]
    assert "<@" not in preview["preview_text"] == client.chat_update.call_args.kwargs["text"]
    assert not Request.objects.exists()


@pytest.mark.parametrize("failure", [None, "timeout", "missing_ts", "declined"])
def test_absence_or_uncertain_notification_never_claims_success_or_reposts(team, failure):
    path = IntakePath.objects.create(team=team, name="Duty", outcome_type="duty_ping", duty_role="editor")
    client = MagicMock()
    if failure:
        member = DutyMember.objects.create(team=team, slack_user_id="U123")
        DutyRosterEntry.objects.create(team=team, date=team_today(team), role="editor", member=member)
        if failure == "timeout":
            client.chat_postMessage.side_effect = TimeoutError()
        elif failure == "declined":
            client.chat_postMessage.return_value = {"ts": "1.1", "ok": False}
        else:
            client.chat_postMessage.return_value = {"ok": True}
    for _ in range(2):
        _submit(team, path, client)
    assert client.chat_postMessage.call_count == int(bool(failure))
    text = client.chat_update.call_args.kwargs["text"]
    assert "was notified" not in text and "will answer" not in text
    assert "Contact the team" in text
    assert not Request.objects.exists()
