"""core/services/log_redact.pseudonymize — pseudonymizes Slack IDs/names for logs.

Routine INFO logs used to write the raw Slack user ID and the person's
display name. This utility gives a stable short fingerprint instead of the
original value — repeat occurrences of the same person in the logs can be
correlated, but who they are can't be recovered from it.
"""

from __future__ import annotations

from core.services.log_redact import pseudonymize


def test_empty_and_none_give_dash():
    assert pseudonymize(None) == "-"
    assert pseudonymize("") == "-"


def test_same_input_gives_same_output():
    assert pseudonymize("U_FAKE_AUTHOR") == pseudonymize("U_FAKE_AUTHOR")


def test_different_inputs_give_different_outputs():
    assert pseudonymize("U_FAKE_AUTHOR") != pseudonymize("U_FAKE_DUTY")


def test_output_does_not_contain_raw_input():
    raw = "U_FAKE_AUTHOR"
    assert raw not in pseudonymize(raw)

    raw_name = "Иван Иванов"
    assert raw_name not in pseudonymize(raw_name)


def test_output_is_short_and_stable_format():
    out = pseudonymize("U_FAKE_AUTHOR")
    assert out.startswith("~")
    assert len(out) == 9  # "~" + 8 hex chars
