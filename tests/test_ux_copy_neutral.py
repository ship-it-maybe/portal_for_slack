from __future__ import annotations

from bolt.blocks import ephemeral, intake_wizard, request_modal
from core.services.payload import encode_payload


def test_request_modal_title_is_neutral():
    """The create-request modal title has no "consultation" wording.

    Evidence: bolt/blocks/request_modal.py build().
    """
    view = request_modal.build(
        zones=[],
        prefilled_question="",
        private_metadata=encode_payload({}),
    )
    assert view["title"]["text"] == "Новое обращение"
    assert "консультац" not in view["title"]["text"].lower()


def test_intake_wizard_path_step_title_is_neutral():
    """Same title on the first step of the intake wizard (path step) too —
    otherwise the title would "jump" between steps of the same wizard.

    Evidence: bolt/blocks/intake_wizard.py build_path_step().
    """
    view = intake_wizard.build_path_step(paths=[], private_metadata=encode_payload({}))
    assert view["title"]["text"] == "Новое обращение"
    assert "консультац" not in view["title"]["text"].lower()


def test_create_prompt_text_is_neutral_and_one_line():
    """The create-prompt ephemeral text has no "consultation" wording, one line.

    Evidence: bolt/blocks/ephemeral.py build_create_prompt().
    """
    payload = {
        "team_id": 1, "channel": "C", "thread_ts": "1.0",
        "invocation_ts": "1.0", "author": "U", "tail": "",
    }
    blocks = ephemeral.build_create_prompt("qa", payload, prefix="!")
    text = blocks[0]["text"]["text"]
    assert "консультац" not in text.lower()
    assert "\n" not in text
    assert "!qa" in text
