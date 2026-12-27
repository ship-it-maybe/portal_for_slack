"""Multi-step intake wizard contracts from path to zone to terminal outcome.

The suite preserves the legacy one-step flow for teams without paths, exercises
both wizard steps and single-zone skipping, creates mirrored requests, handles
instant outcomes without requests, preserves logs across delivery failures, and
documents repeated-submission behavior against a real database and fake client.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from slack_sdk.errors import SlackApiError

from bolt.constants import (
    CREATE_DETAILS_ACTION,
    CREATE_DETAILS_BLOCK,
    CREATE_MODAL_BACK_ACTION,
    CREATE_REQUEST_MODAL,
    CREATE_ZONE_ACTION,
    CREATE_ZONE_BLOCK,
    INTAKE_PATH_BACK_ACTION,
    INTAKE_PATH_ACTION,
    INTAKE_PATH_BLOCK,
    INTAKE_PATH_MODAL,
    INTAKE_ZONE_BACK_ACTION,
    INTAKE_ZONE_ACTION,
    INTAKE_ZONE_BLOCK,
    INTAKE_ZONE_MODAL,
)
from bolt.handlers import create_request
from core.models import (
    DutyMember,
    DutyRosterEntry,
    IntakeOutcomeLog,
    IntakePath,
    IntakeTemplate,
    Request,
    RequestUrgency,
    Team,
    Zone,
    ZoneOutcomeType,
)
from core.services.payload import decode_payload, encode_payload
from core.slack_deeplinks import user_link


@pytest.mark.parametrize("count", [1, 10, 11, 12, 99, 100, 101])
@pytest.mark.parametrize("resolution", [False, True])
@pytest.mark.parametrize("locale", ["en", "ru"])
def test_preview_matches_slack_options(count, resolution, locale):
    """Preview formerly lost descriptions and always drew buttons above Slack's radio limit."""
    from django.utils.translation import override
    from bolt.blocks.intake_wizard import build_path_step, build_zone_step
    from core.dashboards import _build_wizard_preview

    team = _team(resolution_workflow=resolution)
    paths = IntakePath.objects.bulk_create([
        IntakePath(team=team, name=f"Path {i:03}", sort_order=i,
                   description="Long guidance " * 10, is_urgent_flow=(i % 2 == 0))
        for i in range(count)
    ])
    Zone.objects.bulk_create([
        Zone(team=team, intake_path=paths[0], name=f"Topic {i:03}", sort_order=i,
             description="Topic guidance " * 10, outcome_type="mirror")
        for i in range(count)
    ])
    with override(locale):
        preview = _build_wizard_preview(team)
        path_element = build_path_step(paths, "", resolution)["blocks"][0]["element"]
        assert preview["choices"].options == path_element["options"]
        assert preview["choices"].format == path_element["type"]
        zones = list(team.zones.order_by("sort_order", "name"))
        zone_element = build_zone_step(paths[0], zones, "", resolution)["blocks"][0]["element"]
        assert preview["wizard_paths"][0]["choices"].options == zone_element["options"]
        assert preview["wizard_paths"][0]["choices"].format == zone_element["type"]
        assert len(preview["choices"].options) <= 100
        assert preview["choices"].hidden_count == max(0, count - 100)


@pytest.mark.parametrize("count", [1, 10, 11, 12, 99, 100, 101])
@pytest.mark.parametrize("locale", ["en", "ru"])
def test_preview_department_choices_match_slack(count, locale):
    """The required department select has the same ordered, limited labels in both clients."""
    from django.utils.translation import override
    from bolt.blocks.request_modal import _otdel_block
    from core.dashboards import _build_wizard_preview

    team = _team()
    path = _path(team)
    zone = _zone(team, intake_path=path)
    children = Zone.objects.bulk_create([
        Zone(team=team, intake_path=path, parent=zone, name=f"Department {i:03} " + "x" * 80,
             sort_order=i, duty_role=f"role_{i}") for i in range(count)
    ])
    with override(locale):
        choices = _build_wizard_preview(team)["wizard_paths"][0]["rows"][0]["department_choices"]
        actual = _otdel_block([{"id": child.id, "label": child.name} for child in children])[0]["element"]
        assert choices.options == actual["options"]
        assert choices.format == actual["type"] == "static_select"
        assert choices.hidden_count == max(0, count - 100)
        assert "initial_option" not in actual

pytestmark = pytest.mark.django_db


def _team(trigger="qa", **kw):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t", **kw
    )


def _path(team, name="Сообщить о проблеме", **kw):
    return IntakePath.objects.create(team=team, name=name, **kw)


def _template(team, key="tmpl", text="see {channel_link}", **kw):
    return IntakeTemplate.objects.create(team=team, key=key, text=text, **kw)


def _zone(team, name="Баг", **kw):
    return Zone.objects.create(team=team, name=name, **kw)


def _payload(team, **kw):
    base = {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "100.1",
        "invocation_ts": "100.1",
        "author": "U_AUTHOR",
        "tail": "помогите",
        # The instant-outcome text replaces the create-prompt message in
        # place, so the payload carries that message's coordinates.
        "prompt_ts": "100.5",
    }
    base.update(kw)
    return base


def _client():
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.5"}
    client.chat_postEphemeral.return_value = {"ok": True}
    return client


def _button_body(payload):
    return {
        "trigger_id": "T1",
        "actions": [{"value": encode_payload(payload)}],
        "response_url": "",
    }


def _view_submission(callback_id, private_metadata, block_id, action_id, option_value):
    return {
        "id": "V1",
        "callback_id": callback_id,
        "private_metadata": private_metadata,
        "state": {
            "values": {block_id: {action_id: {"selected_option": {"value": str(option_value)}}}}
        },
    }


def test_legacy_team_without_paths_opens_request_modal_directly():
    """A team without active paths opens the request form directly."""
    team = _team()
    _zone(team, name="Домен А")
    _zone(team, name="Домен Б")
    client = _client()

    create_request.handle_create_button(MagicMock(), _button_body(_payload(team)), client)

    client.views_open.assert_called_once()
    view = client.views_open.call_args.kwargs["view"]
    assert view["callback_id"] == CREATE_REQUEST_MODAL
    zone_block = next(b for b in view["blocks"] if b.get("block_id") == CREATE_ZONE_BLOCK)
    values = {o["text"]["text"] for o in zone_block["element"]["options"]}
    assert values == {"Домен А", "Домен Б"}
    # The legacy flow does not preselect a zone.
    assert "initial_option" not in zone_block["element"]


def test_legacy_team_with_single_zone_not_auto_preselected():
    """A single legacy zone must remain unselected outside the wizard."""
    team = _team()
    _zone(team, name="Единственный домен")
    client = _client()

    create_request.handle_create_button(MagicMock(), _button_body(_payload(team)), client)

    view = client.views_open.call_args.kwargs["view"]
    zone_block = next(b for b in view["blocks"] if b.get("block_id") == CREATE_ZONE_BLOCK)
    assert "initial_option" not in zone_block["element"]


def test_wizard_opens_path_step_when_active_paths_exist():
    team = _team()
    p1 = _path(team, name="Сообщить о проблеме", sort_order=0)
    _path(team, name="Задача", sort_order=1)
    _zone(team, name="Баг", intake_path=p1)
    client = _client()

    create_request.handle_create_button(MagicMock(), _button_body(_payload(team)), client)

    client.views_open.assert_called_once()
    view = client.views_open.call_args.kwargs["view"]
    assert view["callback_id"] == INTAKE_PATH_MODAL
    block = next(b for b in view["blocks"] if b.get("block_id") == INTAKE_PATH_BLOCK)
    names = [o["text"]["text"] for o in block["element"]["options"]]
    assert names == ["Сообщить о проблеме", "Задача"]  # sort_order


def test_wizard_inactive_paths_excluded_falls_back_to_legacy_flow():
    """All-inactive paths fall back to the compatible legacy flow."""
    team = _team()
    _path(team, name="Выключенный путь", is_active=False)
    _zone(team, name="Домен")
    client = _client()

    create_request.handle_create_button(MagicMock(), _button_body(_payload(team)), client)

    view = client.views_open.call_args.kwargs["view"]
    assert view["callback_id"] == CREATE_REQUEST_MODAL


def test_wizard_path_step_submit_opens_zone_step_when_multiple_zones():
    team = _team()
    path = _path(team, name="Сообщить о проблеме")
    _zone(team, name="Баг", intake_path=path, sort_order=0)
    _zone(team, name="Инцидент", intake_path=path, sort_order=1)
    client = _client()
    ack = MagicMock()

    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    ack.assert_called_once()
    kwargs = ack.call_args.kwargs
    assert kwargs["response_action"] == "update"
    next_view = kwargs["view"]
    assert next_view["callback_id"] == INTAKE_ZONE_MODAL
    block = next(b for b in next_view["blocks"] if b.get("block_id") == INTAKE_ZONE_BLOCK)
    names = [o["text"]["text"] for o in block["element"]["options"]]
    assert names == ["Баг", "Инцидент"]
    next_payload = decode_payload(next_view["private_metadata"])
    assert next_payload["intake_path_id"] == path.id


def test_wizard_path_step_rejects_deactivated_path_selection():
    """Reject a path deactivated between rendering and submission."""
    team = _team()
    path = _path(team, is_active=False)
    client = _client()
    ack = MagicMock()
    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    ack.assert_called_once()
    assert ack.call_args.kwargs["response_action"] == "errors"


def test_wizard_single_zone_path_skips_zone_step_for_mirror():
    team = _team()
    path = _path(team, name="Консультация")
    zone = _zone(team, name="Общее", intake_path=path, outcome_type=ZoneOutcomeType.MIRROR)
    client = _client()
    ack = MagicMock()
    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    ack.assert_called_once()
    kwargs = ack.call_args.kwargs
    assert kwargs["response_action"] == "update"
    next_view = kwargs["view"]
    # Advance directly to the request form with the only zone selected.
    assert next_view["callback_id"] == CREATE_REQUEST_MODAL
    zone_block = next(b for b in next_view["blocks"] if b.get("block_id") == CREATE_ZONE_BLOCK)
    assert len(zone_block["element"]["options"]) == 1
    assert zone_block["element"]["initial_option"]["value"] == str(zone.id)


def test_wizard_path_with_zero_zones_returns_error():
    team = _team()
    path = _path(team, name="Пустой путь")
    client = _client()
    ack = MagicMock()
    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    ack.assert_called_once()
    assert ack.call_args.kwargs["response_action"] == "errors"


def test_wizard_zone_step_mirror_updates_to_request_modal_with_locked_zone():
    team = _team()
    path = _path(team)
    z1 = _zone(team, name="Баг", intake_path=path, sort_order=0)
    _zone(team, name="Инцидент", intake_path=path, sort_order=1)
    client = _client()
    ack = MagicMock()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, z1.id
    )

    create_request.handle_intake_zone_submit(ack, {}, view, client)

    kwargs = ack.call_args.kwargs
    assert kwargs["response_action"] == "update"
    next_view = kwargs["view"]
    assert next_view["callback_id"] == CREATE_REQUEST_MODAL
    zone_block = next(b for b in next_view["blocks"] if b.get("block_id") == CREATE_ZONE_BLOCK)
    assert [o["value"] for o in zone_block["element"]["options"]] == [str(z1.id)]

    locked_payload = decode_payload(next_view["private_metadata"])
    assert locked_payload["locked_zone_id"] == z1.id


def test_wizard_mirror_outcome_end_to_end_creates_request(monkeypatch):
    """Exercise the complete path-to-zone-to-form mirrored request flow."""
    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *a, **k: "")

    class _Prof:
        name = "Иван"
        department = "Логистика"

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    team = _team()
    path = _path(team)
    zone = _zone(team, name="Общее", intake_path=path, outcome_type=ZoneOutcomeType.MIRROR)
    client = _client()
    ack1 = MagicMock()
    metadata = encode_payload(_payload(team))
    step1_view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack1, {}, step1_view, client)
    anketa_view = ack1.call_args.kwargs["view"]

    submit_view = {
        "state": {
            "values": {
                CREATE_ZONE_BLOCK: {CREATE_ZONE_ACTION: {"selected_option": {"value": str(zone.id)}}},
            }
        },
        "private_metadata": anketa_view["private_metadata"],
    }
    create_request.handle_create_submit(MagicMock(), {}, submit_view, client)

    req = Request.objects.get(team=team)
    assert req.zone_id == zone.id


def test_instant_outcome_stub_link_logs_and_renders_channel_link():
    team = _team()
    path = _path(team)
    zone = _zone(
        team, name="Метрики", intake_path=path,
        outcome_type=ZoneOutcomeType.STUB_LINK, target_channel_id="C123ANLYT",
    )
    client = _client()
    ack = MagicMock()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, zone.id
    )

    create_request.handle_intake_zone_submit(ack, {}, view, client)

    ack.assert_called_once_with()  # close the modal without a response action
    log = IntakeOutcomeLog.objects.get(team=team)
    assert log.zone_id == zone.id
    assert log.intake_path_id == path.id
    assert log.outcome_type == ZoneOutcomeType.STUB_LINK
    assert log.slack_user_id == "U_AUTHOR"

    update_kwargs = client.chat_update.call_args.kwargs
    assert "<#C123ANLYT>" in update_kwargs["text"]
    assert "<@" not in update_kwargs["text"]  # no user mentions


def test_instant_outcome_duty_ping_with_roster_duty_has_exactly_one_mention():
    team = _team()
    path = _path(team)
    zone = _zone(
        team, name="SOS", intake_path=path,
        outcome_type=ZoneOutcomeType.DUTY_PING, duty_role="sos",
    )
    member = DutyMember.objects.create(team=team, slack_user_id="U_DUTY", display_name="Дежурный")
    from django.utils import timezone as dj_tz

    DutyRosterEntry.objects.create(
        team=team, date=dj_tz.now().date(), role="sos", member=member
    )
    client = _client()
    ack = MagicMock()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, zone.id
    )

    create_request.handle_intake_zone_submit(ack, {}, view, client)

    client.chat_postMessage.assert_called_once()
    assert client.chat_postMessage.call_args.kwargs["text"].count("<@U_DUTY>") == 1
    assert "<@" not in client.chat_update.call_args.kwargs["text"]
    log = IntakeOutcomeLog.objects.get(team=team)
    assert log.outcome_type == ZoneOutcomeType.DUTY_PING


def test_instant_outcome_duty_ping_without_duty_falls_back_gracefully():
    """Render fallback text instead of an empty mention when no duty exists."""
    team = _team()
    path = _path(team)
    zone = _zone(
        team, name="SOS", intake_path=path,
        outcome_type=ZoneOutcomeType.DUTY_PING, duty_role="sos",
    )
    client = _client()
    ack = MagicMock()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, zone.id
    )

    create_request.handle_intake_zone_submit(ack, {}, view, client)

    text = client.chat_update.call_args.kwargs["text"]
    assert "<@" not in text
    assert "Дежурный не найден" in text
    client.chat_postMessage.assert_not_called()


def test_instant_outcome_suggest_renders_template_with_user_link():
    team = _team()
    path = _path(team)
    tmpl = _template(team, key="board", text="Смотри доску, {user}")
    zone = _zone(
        team, name="Идея", intake_path=path,
        outcome_type=ZoneOutcomeType.SUGGEST, template=tmpl,
    )
    client = _client()
    ack = MagicMock()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, zone.id
    )

    create_request.handle_intake_zone_submit(ack, {}, view, client)

    text = client.chat_update.call_args.kwargs["text"]
    assert user_link("U_AUTHOR") in text  # profile link rather than a mention
    assert "<@" not in text
    log = IntakeOutcomeLog.objects.get(team=team)
    assert log.outcome_type == ZoneOutcomeType.SUGGEST


def test_instant_outcome_stub_link_without_template_uses_default_text():
    team = _team()
    path = _path(team)
    zone = _zone(
        team, name="Метрики", intake_path=path,
        outcome_type=ZoneOutcomeType.STUB_LINK, target_channel_id="C123CHANX",
    )
    client = _client()
    ack = MagicMock()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, zone.id
    )

    create_request.handle_intake_zone_submit(ack, {}, view, client)

    text = client.chat_update.call_args.kwargs["text"]
    assert "<#C123CHANX>" in text


def test_instant_outcome_log_survives_delivery_failure():
    team = _team()
    path = _path(team)
    zone = _zone(
        team, name="Метрики", intake_path=path,
        outcome_type=ZoneOutcomeType.STUB_LINK, target_channel_id="C123CHANX",
    )
    client = _client()
    client.chat_update.side_effect = SlackApiError(
        "boom", {"error": "internal_error"}
    )
    ack = MagicMock()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, zone.id
    )

    create_request.handle_intake_zone_submit(ack, {}, view, client)  # must not raise

    assert IntakeOutcomeLog.objects.filter(team=team, zone=zone).count() == 1


def test_instant_outcome_sent_even_if_log_create_raises(monkeypatch):
    team = _team()
    path = _path(team)
    zone = _zone(
        team, name="Метрики", intake_path=path,
        outcome_type=ZoneOutcomeType.STUB_LINK, target_channel_id="C123CHANX",
    )
    client = _client()
    ack = MagicMock()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, zone.id
    )

    def _boom(*a, **k):
        raise Exception("db blip")

    monkeypatch.setattr(IntakeOutcomeLog.objects, "create", _boom)

    create_request.handle_intake_zone_submit(ack, {}, view, client)  # must not raise

    assert IntakeOutcomeLog.objects.filter(team=team, zone=zone).count() == 0
    text = client.chat_update.call_args.kwargs["text"]
    assert "<#C123CHANX>" in text


def test_instant_outcome_repeat_submit_logs_each_time_documented():
    """Document that instant outcomes currently have no deduplication constraint.

    Repeating the same view submission creates two logs and two ephemeral
    responses; future idempotency would require an explicit claim key.
    """
    team = _team()
    path = _path(team)
    zone = _zone(
        team, name="Метрики", intake_path=path,
        outcome_type=ZoneOutcomeType.STUB_LINK, target_channel_id="C123CHANX",
    )
    client = _client()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, zone.id
    )

    create_request.handle_intake_zone_submit(MagicMock(), {}, view, client)
    create_request.handle_intake_zone_submit(MagicMock(), {}, view, client)

    assert IntakeOutcomeLog.objects.filter(team=team, zone=zone).count() == 2
    assert client.chat_update.call_count == 2


def test_wizard_path_step_uses_static_select_when_more_than_ten_paths():
    team = _team()
    for i in range(11):
        _path(team, name=f"Путь {i}", description="Первая\nстрока" if i == 0 else " ", sort_order=i)
    client = _client()

    create_request.handle_create_button(MagicMock(), _button_body(_payload(team)), client)

    view = client.views_open.call_args.kwargs["view"]
    block = next(b for b in view["blocks"] if b.get("block_id") == INTAKE_PATH_BLOCK)
    assert block["element"]["type"] == "static_select"
    assert "placeholder" in block["element"]
    assert len(block["element"]["options"]) == 11
    assert block["element"]["options"][0]["description"] == {"type": "plain_text", "text": "Первая строка"}
    assert "description" not in block["element"]["options"][1]


def test_wizard_path_step_uses_radio_buttons_when_ten_or_fewer_paths():
    team = _team()
    for i in range(10):
        _path(team, name=f"Путь {i}", sort_order=i)
    client = _client()

    create_request.handle_create_button(MagicMock(), _button_body(_payload(team)), client)

    view = client.views_open.call_args.kwargs["view"]
    block = next(b for b in view["blocks"] if b.get("block_id") == INTAKE_PATH_BLOCK)
    assert block["element"]["type"] == "radio_buttons"


def test_wizard_zone_step_shows_zone_descriptions_in_radio_buttons():
    team = _team()
    path = _path(team, name="Вопрос")
    _zone(team, name="Баг", description="Компьютер, принтер, Wi-Fi", intake_path=path, sort_order=0)
    _zone(team, name="Доступ", intake_path=path, sort_order=1)
    client = _client()
    ack = MagicMock()
    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    next_view = ack.call_args.kwargs["view"]
    block = next(b for b in next_view["blocks"] if b.get("block_id") == INTAKE_ZONE_BLOCK)
    option = next(o for o in block["element"]["options"] if o["text"]["text"] == "Баг")
    assert option["description"]["text"] == "Компьютер, принтер, Wi-Fi"


def test_wizard_zone_step_sanitizes_multiline_descriptions_for_slack():
    team = _team()
    path = _path(team, name="Вопрос")
    _zone(
        team,
        name="Баг",
        description="Первая строка\n\tВторая строка",
        intake_path=path,
        sort_order=0,
    )
    _zone(team, name="Доступ", intake_path=path, sort_order=1)
    client = _client()
    ack = MagicMock()
    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    next_view = ack.call_args.kwargs["view"]
    block = next(b for b in next_view["blocks"] if b.get("block_id") == INTAKE_ZONE_BLOCK)
    option = next(o for o in block["element"]["options"] if o["text"]["text"] == "Баг")
    assert option["description"]["text"] == "Первая строка Вторая строка"


def test_wizard_zone_step_uses_static_select_when_more_than_ten_zones_and_submit_still_works():
    """A static-select zone step submits through the same selected-option state."""
    team = _team()
    path = _path(team, name="Большой путь")
    zones = [
        _zone(
            team,
            name=f"Домен {i}",
            description="Короткое описание" if i == 0 else "",
            intake_path=path,
            sort_order=i,
        )
        for i in range(11)
    ]
    client = _client()
    ack = MagicMock()
    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    next_view = ack.call_args.kwargs["view"]
    block = next(b for b in next_view["blocks"] if b.get("block_id") == INTAKE_ZONE_BLOCK)
    assert block["element"]["type"] == "static_select"
    assert len(block["element"]["options"]) == 11
    assert block["element"]["options"][0]["description"]["text"] == "Короткое описание"
    assert "description" not in block["element"]["options"][1]
    assert not any(b["type"] == "context" for b in next_view["blocks"])

    # Static select and radio buttons share the same submitted state shape.
    zone_submit_view = _view_submission(
        INTAKE_ZONE_MODAL,
        next_view["private_metadata"],
        INTAKE_ZONE_BLOCK,
        INTAKE_ZONE_ACTION,
        zones[3].id,
    )
    ack2 = MagicMock()
    create_request.handle_intake_zone_submit(ack2, {}, zone_submit_view, client)
    ack2.assert_called_once()
    assert ack2.call_args.kwargs["response_action"] == "update"


def test_wizard_urgent_path_preselects_urgent_checkbox():
    from bolt.constants import CREATE_URGENT_BLOCK

    team = _team()
    path = _path(team, name="Сообщить о проблеме", is_urgent_flow=True)
    zone = _zone(team, name="Общее", intake_path=path, outcome_type=ZoneOutcomeType.MIRROR)
    client = _client()
    ack = MagicMock()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, zone.id
    )

    create_request.handle_intake_zone_submit(ack, {}, view, client)

    next_view = ack.call_args.kwargs["view"]
    urgent_block = next(b for b in next_view["blocks"] if b.get("block_id") == CREATE_URGENT_BLOCK)
    initial = urgent_block["element"]["initial_options"]
    assert [o["value"] for o in initial] == ["urgent"]


def test_wizard_non_urgent_path_does_not_preselect_urgent_checkbox():
    from bolt.constants import CREATE_URGENT_BLOCK

    team = _team()
    path = _path(team, name="Задача", is_urgent_flow=False)
    zone = _zone(team, name="Общее", intake_path=path, outcome_type=ZoneOutcomeType.MIRROR)
    client = _client()
    ack = MagicMock()
    metadata = encode_payload({**_payload(team), "intake_path_id": path.id})
    view = _view_submission(
        INTAKE_ZONE_MODAL, metadata, INTAKE_ZONE_BLOCK, INTAKE_ZONE_ACTION, zone.id
    )

    create_request.handle_intake_zone_submit(ack, {}, view, client)

    next_view = ack.call_args.kwargs["view"]
    urgent_block = next(b for b in next_view["blocks"] if b.get("block_id") == CREATE_URGENT_BLOCK)
    assert "initial_options" not in urgent_block["element"]


def test_wizard_legacy_flow_never_preselects_urgent_checkbox():
    """The legacy one-step flow never preselects wizard urgency."""
    from bolt.constants import CREATE_URGENT_BLOCK

    team = _team()
    _zone(team, name="Домен")
    client = _client()

    create_request.handle_create_button(MagicMock(), _button_body(_payload(team)), client)

    view = client.views_open.call_args.kwargs["view"]
    urgent_block = next(b for b in view["blocks"] if b.get("block_id") == CREATE_URGENT_BLOCK)
    assert "initial_options" not in urgent_block["element"]


def test_wizard_mirror_outcome_resolves_duty_by_zone_duty_role(monkeypatch):
    calls: list = []

    def _fake_resolve(team, client, calendar_gid=None, role="default"):
        calls.append(role)
        return None

    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", _fake_resolve)

    class _Prof:
        name = "Иван"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    team = _team()
    path = _path(team)
    zone = _zone(
        team, name="Общее", intake_path=path,
        outcome_type=ZoneOutcomeType.MIRROR, duty_role="sos",
    )
    client = _client()
    ack1 = MagicMock()
    metadata = encode_payload(_payload(team))
    step1_view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )
    create_request.handle_intake_path_submit(ack1, {}, step1_view, client)
    anketa_view = ack1.call_args.kwargs["view"]

    submit_view = {
        "state": {
            "values": {
                CREATE_ZONE_BLOCK: {CREATE_ZONE_ACTION: {"selected_option": {"value": str(zone.id)}}},
            }
        },
        "private_metadata": anketa_view["private_metadata"],
    }
    create_request.handle_create_submit(MagicMock(), {}, submit_view, client)

    assert calls == ["sos"]


def test_legacy_flow_zone_duty_role_is_used(monkeypatch):
    """A legacy zone without an intake path still resolves duty by its role."""
    calls: list = []

    def _fake_resolve(team, client, calendar_gid=None, role="default"):
        calls.append(role)
        return None

    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", _fake_resolve)

    class _Prof:
        name = "Иван"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    team = _team()
    zone = _zone(team, name="Легаси-домен", duty_role="sos")  # no intake path
    client = _client()
    payload = _payload(team)

    create_request._process_create(
        client, team, payload, zone.id, RequestUrgency.NORMAL, "вопрос"
    )

    assert calls == ["sos"]


def test_back_from_path_step_is_defensive_noop():
    """Treat a stale back action on the first step as a defensive no-op.

    Block actions receive an empty acknowledgement and no modal update because
    there is no earlier step to render.
    """
    team = _team()
    path = _path(team)
    _zone(team, intake_path=path)
    ack = MagicMock()
    client = _client()
    body = {
        "actions": [{"action_id": INTAKE_PATH_BACK_ACTION}],
        "view": {
            "id": "V1",
            "private_metadata": encode_payload(_payload(team)),
            "state": {"values": {}},
        },
    }

    create_request.handle_modal_back(ack, body, client)

    ack.assert_called_once_with()
    client.views_update.assert_not_called()


def test_back_from_zone_step_returns_to_path_step():
    """A back block action acknowledges empty and updates through the client."""
    team = _team()
    path = _path(team)
    _zone(team, name="Баг", intake_path=path)
    _zone(team, name="Инцидент", intake_path=path)
    ack = MagicMock()
    client = _client()
    payload = {**_payload(team), "intake_path_id": path.id}
    body = {
        "actions": [{"action_id": INTAKE_ZONE_BACK_ACTION}],
        "view": {
            "id": "V1",
            "private_metadata": encode_payload(payload),
            "state": {"values": {}},
        },
    }

    create_request.handle_modal_back(ack, body, client)

    ack.assert_called_once_with()
    client.views_update.assert_called_once()
    kwargs = client.views_update.call_args.kwargs
    assert kwargs["view_id"] == "V1"
    assert kwargs["view"]["callback_id"] == INTAKE_PATH_MODAL


def test_back_from_request_modal_returns_to_zone_step_for_multi_zone_path():
    team = _team()
    path = _path(team)
    zone = _zone(team, name="Баг", intake_path=path)
    _zone(team, name="Инцидент", intake_path=path)
    ack = MagicMock()
    client = _client()
    payload = {**_payload(team), "intake_path_id": path.id, "locked_zone_id": zone.id}
    view = create_request._build_request_modal_view(
        team,
        payload,
        encode_payload(payload),
        preselected_zone=zone,
    )
    view["id"] = "V1"
    view["state"] = {"values": {}}
    body = {
        "actions": [{"action_id": CREATE_MODAL_BACK_ACTION}],
        "view": view,
    }

    create_request.handle_modal_back(ack, body, client)

    ack.assert_called_once_with()
    client.views_update.assert_called_once()
    kwargs = client.views_update.call_args.kwargs
    assert kwargs["view_id"] == "V1"
    assert kwargs["view"]["callback_id"] == INTAKE_ZONE_MODAL


def test_back_from_request_modal_returns_to_path_step_for_direct_path():
    team = _team()
    path = _path(team, name="Подборка ссылок")
    ack = MagicMock()
    client = _client()
    payload = {**_payload(team), "intake_path_id": path.id, "path_outcome_direct": True}
    view = create_request._build_request_modal_view(
        team,
        payload,
        encode_payload(payload),
        direct_path=path,
    )
    view["id"] = "V1"
    view["state"] = {"values": {}}
    body = {
        "actions": [{"action_id": CREATE_MODAL_BACK_ACTION}],
        "view": view,
    }

    create_request.handle_modal_back(ack, body, client)

    ack.assert_called_once_with()
    client.views_update.assert_called_once()
    kwargs = client.views_update.call_args.kwargs
    assert kwargs["view_id"] == "V1"
    assert kwargs["view"]["callback_id"] == INTAKE_PATH_MODAL


def test_path_step_has_no_back_block():
    from bolt.blocks import intake_wizard

    team = _team()
    path = _path(team)
    view = intake_wizard.build_path_step([path], encode_payload(_payload(team)))

    assert all(b.get("type") != "actions" for b in view["blocks"])
    # Modal chrome contains submit and close, with no extra body button.
    assert view["submit"]["text"] == "Далее"
    assert view["close"]["text"] == "Отмена"


def test_zone_step_has_back_block_as_last_body_block():
    from bolt.blocks import intake_wizard

    team = _team()
    path = _path(team)
    zone = _zone(team, intake_path=path)
    view = intake_wizard.build_zone_step(path, [zone], encode_payload(_payload(team)))

    last_block = view["blocks"][-1]
    assert last_block["type"] == "actions"
    assert last_block["elements"][0]["action_id"] == INTAKE_ZONE_BACK_ACTION
    assert last_block["elements"][0]["text"]["text"] == "Назад"
    # The only action button uses Slack's default style.
    assert "style" not in last_block["elements"][0]
    assert view["submit"]["text"] == "Далее"
    assert view["close"]["text"] == "Отмена"


def test_path_step_option_text_truncated_at_shared_option_length_limit():
    from bolt.blocks import intake_wizard
    from core.services.intake import MAX_OPTION_TEXT_LENGTH

    team = _team()
    path = _path(team, name="A" * (MAX_OPTION_TEXT_LENGTH + 20))
    view = intake_wizard.build_path_step([path], encode_payload(_payload(team)))

    option = view["blocks"][0]["element"]["options"][0]
    assert len(option["text"]["text"]) == MAX_OPTION_TEXT_LENGTH


def test_zone_step_title_truncated_at_shared_modal_title_length_limit():
    from bolt.blocks import intake_wizard
    from core.services.intake import MAX_MODAL_TITLE_LENGTH

    team = _team()
    path = _path(team, name="A" * (MAX_MODAL_TITLE_LENGTH + 20))
    zone = _zone(team, intake_path=path)
    view = intake_wizard.build_zone_step(path, [zone], encode_payload(_payload(team)))

    assert len(view["title"]["text"]) == MAX_MODAL_TITLE_LENGTH


def test_request_modal_back_block_is_last_body_block_when_present():
    """The request form keeps back in the body and submit or close in chrome."""
    from bolt.blocks import request_modal

    view = request_modal.build(
        zones=[],
        prefilled_question="",
        private_metadata=encode_payload({}),
    )

    last_block = view["blocks"][-1]
    assert last_block["type"] == "actions"
    assert last_block["elements"][0]["action_id"] == CREATE_MODAL_BACK_ACTION
    assert view["submit"]["text"] == "Отправить"
    assert view["close"]["text"] == "Отмена"


def test_back_with_long_cyrillic_details_keeps_metadata_under_slack_limit():
    """Cap a maximum-length Cyrillic draft below Slack's metadata limit."""
    team = _team()
    path = _path(team, name="Вопрос")
    z1 = _zone(team, name="Баг", intake_path=path)
    _zone(team, name="Инцидент", intake_path=path)

    payload = {**_payload(team), "intake_path_id": path.id, "locked_zone_id": z1.id}
    view = {
        "id": "V1",
        "private_metadata": encode_payload(payload),
        "state": {"values": {
            CREATE_DETAILS_BLOCK: {CREATE_DETAILS_ACTION: {"value": "ж" * 1000}},
        }},
    }
    body = {"actions": [{"action_id": CREATE_MODAL_BACK_ACTION}], "view": view}

    ack = MagicMock()
    client = _client()
    create_request.handle_modal_back(ack, body, client)

    client.views_update.assert_called_once()
    sent_view = client.views_update.call_args.kwargs["view"]
    assert len(sent_view["private_metadata"]) <= 3000
    # The capped token remains valid and decodable rather than blindly sliced.
    decoded = decode_payload(sent_view["private_metadata"])
    assert decoded["intake_path_id"] == path.id


def test_back_with_long_cyrillic_details_still_survives_multiple_back_hops():
    """Repeated back navigation recaps the draft instead of growing its token."""
    from bolt.constants import INTAKE_ZONE_BACK_ACTION

    team = _team()
    path = _path(team, name="Вопрос")
    z1 = _zone(team, name="Баг", intake_path=path)
    _zone(team, name="Инцидент", intake_path=path)

    payload = {**_payload(team), "intake_path_id": path.id, "locked_zone_id": z1.id}
    view = {
        "id": "V1",
        "private_metadata": encode_payload(payload),
        "state": {"values": {
            CREATE_DETAILS_BLOCK: {CREATE_DETAILS_ACTION: {"value": "ы" * 1000}},
        }},
    }
    body = {"actions": [{"action_id": CREATE_MODAL_BACK_ACTION}], "view": view}
    ack = MagicMock()
    client = _client()
    create_request.handle_modal_back(ack, body, client)
    zone_step_view = client.views_update.call_args.kwargs["view"]
    assert len(zone_step_view["private_metadata"]) <= 3000

    zone_step_view["id"] = "V1"
    zone_step_view["state"] = {"values": {}}
    body2 = {"actions": [{"action_id": INTAKE_ZONE_BACK_ACTION}], "view": zone_step_view}
    client2 = _client()
    create_request.handle_modal_back(MagicMock(), body2, client2)
    path_step_view = client2.views_update.call_args.kwargs["view"]
    assert len(path_step_view["private_metadata"]) <= 3000


def test_legacy_modal_has_no_back_block():
    team = _team()
    _zone(team, name="Домен А")
    _zone(team, name="Домен Б")
    client = _client()

    create_request.handle_create_button(MagicMock(), _button_body(_payload(team)), client)

    view = client.views_open.call_args.kwargs["view"]
    assert all(b.get("type") != "actions" for b in view["blocks"])


def test_legacy_modal_back_action_id_would_be_dead_if_rendered():
    """A stale legacy back action remains a no-op with nothing to update."""
    team = _team()
    _zone(team, name="Домен А")
    payload = _payload(team)
    view = create_request._build_request_modal_view(team, payload, encode_payload(payload))

    ack = MagicMock()
    client = _client()
    view["id"] = "V1"
    view["state"] = {"values": {}}
    body = {"actions": [{"action_id": CREATE_MODAL_BACK_ACTION}], "view": view}
    create_request.handle_modal_back(ack, body, client)

    client.views_update.assert_not_called()


def test_path_step_truncates_over_max_static_select_options():
    from bolt.blocks import intake_wizard
    from core.services.intake import MAX_STATIC_SELECT_OPTIONS

    team = _team()
    paths = IntakePath.objects.bulk_create(
        [IntakePath(team=team, name=f"Путь {i:04d}", sort_order=i, is_active=True)
         for i in range(MAX_STATIC_SELECT_OPTIONS + 10)]
    )
    view = intake_wizard.build_path_step(
        sorted(paths, key=lambda p: p.sort_order), encode_payload(_payload(team))
    )

    element = view["blocks"][0]["element"]
    assert element["type"] == "static_select"  # more than ten uses a dropdown
    assert len(element["options"]) == MAX_STATIC_SELECT_OPTIONS
    note_block = next(b for b in view["blocks"] if b.get("type") == "context")
    assert str(MAX_STATIC_SELECT_OPTIONS) in note_block["elements"][0]["text"]


def test_zone_step_truncates_over_max_static_select_options():
    from bolt.blocks import intake_wizard
    from core.services.intake import MAX_STATIC_SELECT_OPTIONS

    team = _team()
    path = _path(team)
    zones = Zone.objects.bulk_create(
        [Zone(team=team, name=f"Домен {i:04d}", intake_path=path, sort_order=i, is_active=True)
         for i in range(MAX_STATIC_SELECT_OPTIONS + 10)]
    )
    view = intake_wizard.build_zone_step(
        path, sorted(zones, key=lambda z: z.sort_order), encode_payload(_payload(team))
    )

    element = view["blocks"][0]["element"]
    assert element["type"] == "static_select"
    assert len(element["options"]) == MAX_STATIC_SELECT_OPTIONS


def test_legacy_request_modal_zone_block_truncates_over_max_static_select_options():
    from bolt.blocks import request_modal
    from core.services.intake import MAX_STATIC_SELECT_OPTIONS

    team = _team()
    zones = Zone.objects.bulk_create(
        [Zone(team=team, name=f"Домен {i:04d}", sort_order=i, is_active=True)
         for i in range(MAX_STATIC_SELECT_OPTIONS + 10)]
    )
    view = request_modal.build(
        zones=sorted(zones, key=lambda z: z.sort_order),
        prefilled_question="",
        private_metadata=encode_payload({}),
    )

    zone_block = next(b for b in view["blocks"] if b.get("block_id") == CREATE_ZONE_BLOCK)
    assert len(zone_block["element"]["options"]) == MAX_STATIC_SELECT_OPTIONS
    note_block = next(
        b for b in view["blocks"]
        if b.get("type") == "context" and "ограничение Slack" in b["elements"][0]["text"]
    )
    assert str(MAX_STATIC_SELECT_OPTIONS) in note_block["elements"][0]["text"]
