"""Detect encoding damage in translated interface strings."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bolt.constants import INTAKE_PATH_ACTION, INTAKE_PATH_BLOCK, INTAKE_PATH_MODAL
from bolt.handlers import create_request
from core.models import IntakePath, Team, Zone, ZoneOutcomeType
from core.services.intake import has_direct_outcome
from core.services.payload import encode_payload

pytestmark = pytest.mark.django_db


def _team(trigger="mjb", **kw):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t", **kw
    )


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


def test_intake_path_direct_outcome_and_zones_conflict_error_is_valid_cyrillic():
    team = _team()
    path = IntakePath.objects.create(
        team=team, name="Сломанный путь", outcome_type=ZoneOutcomeType.MIRROR
    )
    Zone.objects.create(team=team, name="Баг", intake_path=path)
    client = _client()
    ack = MagicMock()
    metadata = encode_payload(_payload(team))
    view = _view_submission(
        INTAKE_PATH_MODAL, metadata, INTAKE_PATH_BLOCK, INTAKE_PATH_ACTION, path.id
    )

    create_request.handle_intake_path_submit(ack, {}, view, client)

    ack.assert_called_once()
    kwargs = ack.call_args.kwargs
    assert kwargs["response_action"] == "errors"
    message = kwargs["errors"][INTAKE_PATH_BLOCK]
    assert message == (
        "У этого типа обращения одновременно заданы и прямая концовка, и домены. "
        "Попросите админа оставить что-то одно."
    )
    # Explicit negative: mojibake bytes (a Cyrillic UTF-8 lead byte followed
    # by an extended-latin1 continuation byte) don't appear.
    assert not re.search(r"[Р][\x80-\xFF]", message)


def test_intake_path_stale_after_deactivation_error_is_valid_cyrillic():
    from bolt.constants import CREATE_DETAILS_BLOCK, CREATE_REQUEST_MODAL

    team = _team()
    path = IntakePath.objects.create(
        team=team, name="Живой путь", outcome_type=ZoneOutcomeType.MIRROR
    )
    payload = _payload(team, intake_path_id=path.id, path_outcome_direct=True)
    metadata = encode_payload(payload)
    view = {
        "id": "V1",
        "callback_id": CREATE_REQUEST_MODAL,
        "private_metadata": metadata,
        "state": {"values": {}},
    }
    client = _client()
    ack = MagicMock()

    # The path was deactivated between showing the modal and submitting →
    # outcome_type no longer matches the expected MIRROR for the
    # direct_path_outcome branch.
    path.outcome_type = ""
    path.save(update_fields=["outcome_type"])

    create_request.handle_create_submit(ack, {}, view, client)

    ack.assert_called_once()
    kwargs = ack.call_args.kwargs
    assert kwargs["response_action"] == "errors"
    message = kwargs["errors"][CREATE_DETAILS_BLOCK]
    assert message == "Тип обращения уже изменился или стал недоступен. Начните заново."
    assert not re.search(r"[Р][\x80-\xFF]", message)


def test_direct_outcome_keeps_its_translated_label():
    from django.utils.translation import override

    path = IntakePath(name="Доступ", outcome_type="")
    assert not has_direct_outcome(path)
    path.outcome_type = ZoneOutcomeType.MIRROR
    assert has_direct_outcome(path)
    with override("ru"):
        assert path.get_outcome_type_display() == "Создать обращение"
    with override("en"):
        assert path.get_outcome_type_display() == "Create a request"


_MOJIBAKE_RE = re.compile(r"[Р][\x80-\xFF]|[С][\x80-\xFF]")
_REPO_ROOT = Path(__file__).resolve().parent.parent


def _iter_py_files(*dirs: str):
    for d in dirs:
        base = _REPO_ROOT / d
        if not base.exists():
            continue
        yield from base.rglob("*.py")


def test_no_mojibake_in_bolt_and_core_source():
    offenders: list[str] = []
    for path in _iter_py_files("bolt", "core"):
        if "migrations" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if _MOJIBAKE_RE.search(text):
            offenders.append(str(path.relative_to(_REPO_ROOT)))
    assert offenders == [], f"mojibake found in: {offenders}"
