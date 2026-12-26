"""Structural "Department" select in the intake form.
`request_modal.build()` renders it RIGHT AFTER the domain block, only when
the preselected domain has active `children` (departments). Required
(`optional=False`), no `initial_option` (deliberate choice, no default).

Evidence: bolt/blocks/request_modal.py (`_otdel_block`, `build`),
bolt/constants.py (`CREATE_OTDEL_BLOCK`/`CREATE_OTDEL_ACTION`).
"""

from __future__ import annotations

from bolt.blocks import request_modal
from bolt.constants import (
    CREATE_DETAILS_BLOCK,
    CREATE_OTDEL_ACTION,
    CREATE_OTDEL_BLOCK,
    CREATE_URGENT_BLOCK,
    CREATE_ZONE_BLOCK,
)
from core.services.intake import MAX_OPTION_TEXT_LENGTH, MAX_STATIC_SELECT_OPTIONS


def _block_ids(view: dict) -> list[str | None]:
    return [b.get("block_id") for b in view["blocks"]]


def test_otdel_block_shown_when_departments_and_required():
    view = request_modal.build(
        zones=[],
        prefilled_question="",
        private_metadata="{}",
        department_options=[{"id": 10, "label": "Почта"}, {"id": 11, "label": "Соцсети"}],
    )
    assert CREATE_OTDEL_BLOCK in _block_ids(view)
    blk = next(b for b in view["blocks"] if b.get("block_id") == CREATE_OTDEL_BLOCK)
    assert blk["optional"] is False
    assert "initial_option" not in blk["element"]  # deliberate: no default
    assert blk["element"]["action_id"] == CREATE_OTDEL_ACTION
    values = [o["text"]["text"] for o in blk["element"]["options"]]
    assert values == ["Почта", "Соцсети"]


def test_otdel_block_absent_without_departments():
    view = request_modal.build(zones=[], prefilled_question="", private_metadata="{}")
    assert CREATE_OTDEL_BLOCK not in _block_ids(view)


def test_otdel_block_placed_right_after_zone_block():
    class _Zone:
        def __init__(self, id_: int, name: str) -> None:
            self.id = id_
            self.name = name

    view = request_modal.build(
        zones=[_Zone(1, "Домен")],
        prefilled_question="",
        private_metadata="{}",
        department_options=[{"id": 10, "label": "Почта"}],
    )
    ids = _block_ids(view)
    zone_idx = ids.index(CREATE_ZONE_BLOCK)
    assert ids[zone_idx + 1] == CREATE_OTDEL_BLOCK


def test_otdel_block_caps_options_at_slack_static_select_limit():
    """Slack `static_select` hard-caps at 100 options — over the limit,
    `views.open`/`views.update` reject the whole payload. More than 100
    departments must not break opening the modal: the list gets truncated
    and a context hint appears."""
    many_options = [{"id": i, "label": f"Отдел {i}"} for i in range(1, 151)]

    view = request_modal.build(
        zones=[],
        prefilled_question="",
        private_metadata="{}",
        department_options=many_options,
    )

    blk = next(b for b in view["blocks"] if b.get("block_id") == CREATE_OTDEL_BLOCK)
    assert len(blk["element"]["options"]) == MAX_STATIC_SELECT_OPTIONS

    hint = next(
        b
        for b in view["blocks"]
        if b.get("type") == "context" and "150" in b["elements"][0]["text"]
    )
    assert str(MAX_STATIC_SELECT_OPTIONS) in hint["elements"][0]["text"]


def test_otdel_block_under_limit_has_no_truncation_hint():
    """Sanity: the normal case (≤100 departments) shows no truncation
    hint — it's only needed when the limit is actually exceeded."""
    view = request_modal.build(
        zones=[],
        prefilled_question="",
        private_metadata="{}",
        department_options=[{"id": 10, "label": "Почта"}, {"id": 11, "label": "Соцсети"}],
    )

    assert not any(b.get("type") == "context" and "Slack" in b["elements"][0]["text"] for b in view["blocks"])


def test_otdel_block_option_text_truncated_at_shared_option_length_limit():
    """The option-text truncation reads the same constant as the
    admin-side save validation (`Zone.clean()`, `core/models.py`) — a guard
    against the runtime truncation and the validation drifting apart."""
    long_label = "Д" * (MAX_OPTION_TEXT_LENGTH + 20)

    view = request_modal.build(
        zones=[],
        prefilled_question="",
        private_metadata="{}",
        department_options=[{"id": 10, "label": long_label}],
    )

    blk = next(b for b in view["blocks"] if b.get("block_id") == CREATE_OTDEL_BLOCK)
    assert len(blk["element"]["options"][0]["text"]["text"]) == MAX_OPTION_TEXT_LENGTH


def test_build_has_no_custom_field_blocks():
    class _Zone:
        def __init__(self, id_: int, name: str) -> None:
            self.id = id_
            self.name = name

    view = request_modal.build(
        zones=[_Zone(1, "Домен")],
        prefilled_question="",
        private_metadata="{}",
        department_options=[{"id": 10, "label": "Почта"}],
    )

    block_ids = _block_ids(view)
    action_ids = [
        el.get("action_id")
        for b in view["blocks"]
        for el in ([b.get("accessory")] if b.get("accessory") else [b.get("element")])
        if el
    ]
    # Legacy contract: intake field block_id was "ff_<key>", action_id "ffa_<key>".
    assert not any(str(bid).startswith("ff_") for bid in block_ids)
    assert not any(str(aid).startswith("ffa_") for aid in action_ids)


def test_build_contains_exactly_zone_otdel_details_urgency_and_back():
    """Full modal contract after removing the intake form: zone, department
    (when the domain has children), details, urgency, "Back" — nothing
    else."""

    class _Zone:
        def __init__(self, id_: int, name: str) -> None:
            self.id = id_
            self.name = name

    view = request_modal.build(
        zones=[_Zone(1, "Домен")],
        prefilled_question="",
        private_metadata="{}",
        department_options=[{"id": 10, "label": "Почта"}],
    )

    block_ids = _block_ids(view)
    assert CREATE_ZONE_BLOCK in block_ids
    assert CREATE_OTDEL_BLOCK in block_ids
    assert CREATE_DETAILS_BLOCK in block_ids
    assert CREATE_URGENT_BLOCK in block_ids
    # The "Back" actions block has no block_id of its own — count by type.
    action_blocks = [b for b in view["blocks"] if b.get("type") == "actions"]
    assert len(action_blocks) == 1

    # Exactly the expected block_id set — no leftover intake-field blocks.
    non_null_ids = [bid for bid in block_ids if bid is not None]
    assert set(non_null_ids) == {
        CREATE_ZONE_BLOCK,
        CREATE_OTDEL_BLOCK,
        CREATE_DETAILS_BLOCK,
        CREATE_URGENT_BLOCK,
    }


def test_build_without_departments_has_zone_details_urgency_only():
    class _Zone:
        def __init__(self, id_: int, name: str) -> None:
            self.id = id_
            self.name = name

    view = request_modal.build(
        zones=[_Zone(1, "Домен")], prefilled_question="", private_metadata="{}"
    )

    block_ids = [bid for bid in _block_ids(view) if bid is not None]
    assert set(block_ids) == {CREATE_ZONE_BLOCK, CREATE_DETAILS_BLOCK, CREATE_URGENT_BLOCK}
