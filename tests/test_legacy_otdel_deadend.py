from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from bolt.constants import (
    CREATE_DETAILS_ACTION,
    CREATE_DETAILS_BLOCK,
    CREATE_OTDEL_BLOCK,
    CREATE_ZONE_ACTION,
    CREATE_ZONE_BLOCK,
)
from bolt.handlers import create_request
from core.models import Request, Team, Zone, ZoneOutcomeType
from core.services.payload import encode_payload

pytestmark = pytest.mark.django_db


def _setup_legacy_team_with_departments():
    team = Team.objects.create(
        trigger="legacy", internal_channel_id="C_INT", created_by="t"
    )
    domain = Zone.objects.create(
        team=team,
        name="Работа с обращениями",
        duty_role="domain_lead",
        outcome_type=ZoneOutcomeType.MIRROR,
    )
    Zone.objects.create(
        team=team, name="Почта", parent=domain, duty_role="mail_lead",
        outcome_type=ZoneOutcomeType.MIRROR,
    )
    return team, domain


def _payload(team):
    return {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "100.1",
        "invocation_ts": "100.1",
        "author": "U_AUTHOR",
        "tail": "помогите",
        "response_url": "",
    }


def _client():
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.5"}
    client.chat_postEphemeral.return_value = {"ok": True}
    return client


def test_legacy_modal_has_no_otdel_block_even_for_domain_with_departments():
    """The legacy view (no intake paths) doesn't render the "Department"
    select, even when the offered domain has departments — that block only
    appears in the intake wizard."""
    team, domain = _setup_legacy_team_with_departments()
    payload = _payload(team)
    metadata = encode_payload(payload)

    view = create_request._build_request_modal_view(team, payload, metadata)

    block_ids = {b.get("block_id") for b in view["blocks"]}
    assert CREATE_OTDEL_BLOCK not in block_ids
    zone_block = next(b for b in view["blocks"] if b.get("block_id") == CREATE_ZONE_BLOCK)
    offered = {o["value"] for o in zone_block["element"]["options"]}
    assert str(domain.id) in offered


def test_legacy_flow_creates_request_for_domain_with_departments(monkeypatch):
    """Submitting the legacy flow for a domain with departments creates a
    request (not a dead end); the on-call person resolves from the domain's
    `zone.duty_role`, no department is selected."""
    calls: list[str] = []

    def _fake_resolve(team, client, calendar_gid=None, role="default"):
        calls.append(role)
        return None

    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", _fake_resolve)

    class _Prof:
        name = "Иван"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())

    team, domain = _setup_legacy_team_with_departments()
    payload = _payload(team)
    metadata = encode_payload(payload)

    submit_view = {
        "id": "V1",
        "private_metadata": metadata,
        "state": {
            "values": {
                CREATE_ZONE_BLOCK: {
                    CREATE_ZONE_ACTION: {"selected_option": {"value": str(domain.id)}}
                },
                CREATE_DETAILS_BLOCK: {
                    CREATE_DETAILS_ACTION: {"value": "не работает почта"}
                },
            }
        },
    }
    ack = MagicMock()

    create_request.handle_create_submit(ack, {}, submit_view, _client())

    ack.assert_called_once_with()
    req = Request.objects.get(team=team)
    assert req.zone_id == domain.id
    assert calls == ["domain_lead"]
