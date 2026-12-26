"""Submitting the modal resolves the outcome by the selected department —
a domain with active `children` opens the modal with a required "Department"
select; submitting without a choice gives a block error, and with a choice
the `Request` is filed with the duty person from the **department's**
`duty_role`, not the domain's.

Scenario and helpers follow `tests/test_intake_wizard.py`: a fake `client`,
a real DB, `_resolve_duty_best_effort` mocked to capture the passed role
(`role=`).

Evidence: bolt/handlers/create_request.py (`_submit_for_zone`,
`handle_create_submit`, `_process_create`), bolt/blocks/request_modal.py
(`department_options`).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from bolt.constants import (
    CREATE_OTDEL_ACTION,
    CREATE_OTDEL_BLOCK,
    CREATE_REQUEST_MODAL,
    CREATE_ZONE_ACTION,
    CREATE_ZONE_BLOCK,
    INTAKE_PATH_ACTION,
    INTAKE_PATH_BLOCK,
    INTAKE_PATH_MODAL,
)
from bolt.handlers import create_request
from core.models import IntakePath, Request, Team, Zone, ZoneOutcomeType
from core.services.payload import encode_payload

pytestmark = pytest.mark.django_db


def _team(trigger="qa", **kw):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t", **kw
    )


def _path(team, name="Работа с обращениями", **kw):
    return IntakePath.objects.create(team=team, name=name, **kw)


def _zone(team, name="Общее", **kw):
    return Zone.objects.create(team=team, name=name, **kw)


def _payload(team, **kw):
    base = {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "100.1",
        "invocation_ts": "100.1",
        "author": "U_AUTHOR",
        "tail": "помогите",
        "response_url": "",
    }
    base.update(kw)
    return base


def _client():
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.5"}
    client.chat_postEphemeral.return_value = {"ok": True}
    return client


def _view_submission(callback_id, private_metadata, block_id, action_id, option_value):
    return {
        "id": "V1",
        "callback_id": callback_id,
        "private_metadata": private_metadata,
        "state": {
            "values": {block_id: {action_id: {"selected_option": {"value": str(option_value)}}}}
        },
    }


def _domain_with_departments(team, path):
    domain = _zone(
        team, name="Работа с обращениями", intake_path=path,
        outcome_type=ZoneOutcomeType.MIRROR,
    )
    mail = _zone(team, name="Почта", intake_path=path, parent=domain, duty_role="mail_lead")
    social = _zone(team, name="Соцсети", intake_path=path, parent=domain, duty_role="social_lead")
    return domain, mail, social


def test_submit_for_zone_opens_modal_with_department_options():
    team = _team()
    path = _path(team)
    domain, mail, social = _domain_with_departments(team, path)
    client = _client()
    ack = MagicMock()
    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    ack.assert_called_once()
    next_view = ack.call_args.kwargs["view"]
    assert next_view["callback_id"] == CREATE_REQUEST_MODAL
    blk = next(b for b in next_view["blocks"] if b.get("block_id") == CREATE_OTDEL_BLOCK)
    assert blk["optional"] is False
    labels = {o["text"]["text"] for o in blk["element"]["options"]}
    assert labels == {"Почта", "Соцсети"}


def test_submit_for_zone_without_children_has_no_department_block():
    team = _team()
    path = _path(team)
    _zone(team, name="Общее", intake_path=path, outcome_type=ZoneOutcomeType.MIRROR)
    client = _client()
    ack = MagicMock()
    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    next_view = ack.call_args.kwargs["view"]
    ids = [b.get("block_id") for b in next_view["blocks"]]
    assert CREATE_OTDEL_BLOCK not in ids


def test_submit_for_zone_inactive_children_only_has_no_department_block():
    """All children inactive — behave as a domain with no children."""
    team = _team()
    path = _path(team)
    domain, mail, social = _domain_with_departments(team, path)
    mail.is_active = False
    mail.save(update_fields=["is_active"])
    social.is_active = False
    social.save(update_fields=["is_active"])
    client = _client()
    ack = MagicMock()
    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    next_view = ack.call_args.kwargs["view"]
    ids = [b.get("block_id") for b in next_view["blocks"]]
    assert CREATE_OTDEL_BLOCK not in ids


def test_submit_without_department_selection_errors_on_otdel_block():
    """The intake wizard renders CREATE_OTDEL_BLOCK (a domain with
    departments) — Slack always includes the state of a rendered input block
    in `state.values`, even with no selection (`selected_option: None`),
    rather than omitting the block_id entirely (the guard
    `CREATE_OTDEL_BLOCK in values` distinguishes exactly this from the
    legacy flow, where the block isn't in the view at all)."""
    team = _team()
    path = _path(team)
    domain, mail, social = _domain_with_departments(team, path)
    client = _client()

    submit_view = {
        "state": {
            "values": {
                CREATE_ZONE_BLOCK: {
                    CREATE_ZONE_ACTION: {"selected_option": {"value": str(domain.id)}}
                },
                CREATE_OTDEL_BLOCK: {
                    CREATE_OTDEL_ACTION: {"selected_option": None}
                },
            }
        },
        "private_metadata": encode_payload(_payload(team)),
    }
    ack = MagicMock()

    create_request.handle_create_submit(ack, {}, submit_view, client)

    ack.assert_called_once()
    assert ack.call_args.kwargs["response_action"] == "errors"
    assert CREATE_OTDEL_BLOCK in ack.call_args.kwargs["errors"]
    assert Request.objects.count() == 0


def test_submit_with_department_selection_resolves_child_duty_role(monkeypatch):
    calls: list[str] = []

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
    domain, mail, social = _domain_with_departments(team, path)
    client = _client()

    submit_view = {
        "state": {
            "values": {
                CREATE_ZONE_BLOCK: {
                    CREATE_ZONE_ACTION: {"selected_option": {"value": str(domain.id)}}
                },
                CREATE_OTDEL_BLOCK: {
                    CREATE_OTDEL_ACTION: {"selected_option": {"value": str(mail.id)}}
                },
            }
        },
        "private_metadata": encode_payload(_payload(team)),
    }

    create_request.handle_create_submit(MagicMock(), {}, submit_view, client)

    assert calls == ["mail_lead"]
    req = Request.objects.get(team=team)
    assert req.zone_id == domain.id


def test_submit_with_different_department_resolves_different_duty_role(monkeypatch):
    calls: list[str] = []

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
    domain, mail, social = _domain_with_departments(team, path)
    client = _client()

    submit_view = {
        "state": {
            "values": {
                CREATE_ZONE_BLOCK: {
                    CREATE_ZONE_ACTION: {"selected_option": {"value": str(domain.id)}}
                },
                CREATE_OTDEL_BLOCK: {
                    CREATE_OTDEL_ACTION: {"selected_option": {"value": str(social.id)}}
                },
            }
        },
        "private_metadata": encode_payload(_payload(team)),
    }

    create_request.handle_create_submit(MagicMock(), {}, submit_view, client)

    assert calls == ["social_lead"]


def test_submit_with_stale_department_id_errors_defensively():
    """The department was deactivated/deleted between opening the modal and
    submitting — a block error, not a crash and not a silent pass-through
    with the wrong role."""
    team = _team()
    path = _path(team)
    domain, mail, social = _domain_with_departments(team, path)
    other_team = _team(trigger="other")
    foreign_zone = _zone(other_team, name="Чужой")
    client = _client()

    submit_view = {
        "state": {
            "values": {
                CREATE_ZONE_BLOCK: {
                    CREATE_ZONE_ACTION: {"selected_option": {"value": str(domain.id)}}
                },
                CREATE_OTDEL_BLOCK: {
                    CREATE_OTDEL_ACTION: {"selected_option": {"value": str(foreign_zone.id)}}
                },
            }
        },
        "private_metadata": encode_payload(_payload(team)),
    }
    ack = MagicMock()

    create_request.handle_create_submit(ack, {}, submit_view, client)

    ack.assert_called_once()
    assert ack.call_args.kwargs["response_action"] == "errors"
    assert CREATE_OTDEL_BLOCK in ack.call_args.kwargs["errors"]
    assert Request.objects.count() == 0
