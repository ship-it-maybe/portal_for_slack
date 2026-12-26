"""Button overflow + inconsistent styles.

Slack doesn't let you color the modal/font — the only available button
"color" is `style: default|primary|danger`. Invariant across all screens: no
more than 5 elements per `actions` group (Block Kit limit) and no more than
one `primary` (one main action per group, the rest default; `danger` only
for destructive actions, which the intake flow doesn't have).

Scope: bolt/blocks/intake_wizard.py, request_modal.py, ephemeral.py,
answer_modal.py, clarify_modal.py — everywhere actions buttons appear.
answer_modal.py/clarify_modal.py don't use them at all (only input/context +
chrome submit/close) — the test below locks that in as a regression guard
(an actions block that violates the limit won't slip through unnoticed).

Evidence: bolt/blocks/intake_wizard.py (_back_block), bolt/blocks/request_modal.py
(_back_block), bolt/blocks/ephemeral.py (build_create_prompt), bolt/blocks/answer_modal.py,
bolt/blocks/clarify_modal.py.
"""

from __future__ import annotations

from types import SimpleNamespace

from bolt.blocks import answer_modal, clarify_modal, ephemeral, intake_wizard, request_modal
from core.services.payload import encode_payload

_MAX_ACTIONS_ELEMENTS = 5


def _fake_path(id_=1, name="Путь", description=""):
    return SimpleNamespace(id=id_, name=name, description=description)


def _fake_zone(id_=1, name="Домен", description=""):
    return SimpleNamespace(id=id_, name=name, description=description)


def _assert_actions_blocks_sane(view: dict) -> None:
    for block in view.get("blocks", []):
        if block.get("type") != "actions":
            continue
        elements = block.get("elements", [])
        assert len(elements) <= _MAX_ACTIONS_ELEMENTS, (
            f"Block has {len(elements)} actions. Slack allows {_MAX_ACTIONS_ELEMENTS}."
        )
        primaries = [e for e in elements if e.get("style") == "primary"]
        assert len(primaries) <= 1, "Only one primary button is allowed in an action group."


def test_intake_path_step_actions_groups_within_limits():
    view = intake_wizard.build_path_step(
        [_fake_path(1, "А"), _fake_path(2, "Б")], encode_payload({})
    )
    _assert_actions_blocks_sane(view)


def test_intake_zone_step_actions_groups_within_limits():
    path = _fake_path()
    view = intake_wizard.build_zone_step(
        path, [_fake_zone(1, "А"), _fake_zone(2, "Б")], encode_payload({})
    )
    _assert_actions_blocks_sane(view)


def test_request_modal_actions_groups_within_limits():
    view = request_modal.build(
        zones=[_fake_zone(1, "А"), _fake_zone(2, "Б")],
        prefilled_question="",
        private_metadata=encode_payload({}),
    )
    _assert_actions_blocks_sane(view)


def test_create_prompt_actions_groups_within_limits():
    payload = {
        "team_id": 1, "channel": "C", "thread_ts": "1.0",
        "invocation_ts": "1.0", "author": "U", "tail": "",
    }
    blocks = ephemeral.build_create_prompt("qa", payload, prefix="!")
    _assert_actions_blocks_sane({"blocks": blocks})

    # The only primary action in the group is "Create request" (primary);
    # "Not needed" is default (doesn't pull attention).
    actions_block = next(b for b in blocks if b["type"] == "actions")
    create_btn = next(
        e for e in actions_block["elements"] if e["text"]["text"] == "Создать запрос"
    )
    cancel_btn = next(
        e for e in actions_block["elements"] if e["text"]["text"] == "Не нужно"
    )
    assert create_btn.get("style") == "primary"
    assert cancel_btn.get("style") is None


def test_answer_modal_has_no_actions_blocks():
    """The answer modal is only input/context + chrome submit/close, with
    no separate actions block with buttons."""
    view = answer_modal.build(request_id=1, private_metadata=encode_payload({}))
    _assert_actions_blocks_sane(view)
    assert all(b.get("type") != "actions" for b in view["blocks"])


def test_clarify_modal_has_no_actions_blocks():
    view = clarify_modal.build(request_id=1, private_metadata=encode_payload({}))
    _assert_actions_blocks_sane(view)
    assert all(b.get("type") != "actions" for b in view["blocks"])
