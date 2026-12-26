"""`core/services/intake.py` — pure functions, NO Django DB. Model/DB-dependent
tests are in `tests/test_intake_models.py`.
"""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError

from core.models import Zone, ZoneOutcomeType
from core.services.intake import (
    format_channel_link,
    format_duty_mention,
    needs_request,
    outcome_problems,
    render_template,
    validate_template_placeholders,
)


def test_validate_accepts_all_known_placeholders():
    validate_template_placeholders("{duty_mention} {channel_link} {user}")  # no raise


def test_validate_accepts_text_without_placeholders():
    validate_template_placeholders("plain text, no braces")  # no raise


def test_validate_accepts_empty_text():
    validate_template_placeholders("")  # no raise


def test_validate_rejects_unknown_placeholder():
    with pytest.raises(ValidationError):
        validate_template_placeholders("hello {sla_hours}")  # Phase 2, not in the MVP list


def test_validate_rejects_typo_placeholder():
    with pytest.raises(ValidationError):
        validate_template_placeholders("ping {duty_mnetion}")


def test_validate_rejects_links_placeholder():
    # {links} was removed —
    # it never had a data source and would remain a landmine in the template.
    with pytest.raises(ValidationError):
        validate_template_placeholders("board: {links}")


def test_render_template_substitutes_all_placeholders():
    text = "{duty_mention}: вопрос от {user}. См. {channel_link}."
    rendered = render_template(
        text,
        duty_mention="<@U_DUTY>",
        channel_link="<#C_CHAN>",
        user="<@U_AUTHOR>",
    )
    assert rendered == "<@U_DUTY>: вопрос от <@U_AUTHOR>. См. <#C_CHAN>."


def test_render_template_missing_placeholder_defaults_to_empty():
    rendered = render_template("ping {duty_mention} now")
    assert rendered == "ping  now"


def test_render_template_leaves_unrelated_braces_untouched():
    # String substitution (not str.format) — doesn't choke on an unrelated "{" in the text.
    rendered = render_template("see {channel_link} { note }", channel_link="<#C1>")
    assert rendered == "see <#C1> { note }"


def test_format_duty_mention_wraps_id():
    assert format_duty_mention("U123") == "<@U123>"


def test_format_duty_mention_empty_for_none():
    assert format_duty_mention(None) == ""
    assert format_duty_mention("") == ""


def test_format_channel_link_wraps_id():
    assert format_channel_link("C123") == "<#C123>"


def test_format_channel_link_keeps_channel_name_with_hash():
    assert format_channel_link("#team-questions-public") == "#team-questions-public"


def test_format_channel_link_adds_hash_for_channel_name():
    assert format_channel_link("team-questions-public") == "#team-questions-public"


def test_format_channel_link_empty_for_none():
    assert format_channel_link(None) == ""
    assert format_channel_link("") == ""


def test_needs_request_true_for_mirror():
    assert needs_request(ZoneOutcomeType.MIRROR) is True


@pytest.mark.parametrize(
    "outcome_type",
    [ZoneOutcomeType.STUB_LINK, ZoneOutcomeType.DUTY_PING, ZoneOutcomeType.SUGGEST],
)
def test_needs_request_false_for_instant_outcomes(outcome_type):
    assert needs_request(outcome_type) is False


def test_outcome_problems_empty_for_mirror():
    zone = Zone(outcome_type=ZoneOutcomeType.MIRROR)
    assert outcome_problems(zone) == []


def test_outcome_problems_duty_ping_missing_role():
    zone = Zone(outcome_type=ZoneOutcomeType.DUTY_PING, duty_role="")
    assert outcome_problems(zone) != []


def test_outcome_problems_duty_ping_ok_with_role():
    zone = Zone(outcome_type=ZoneOutcomeType.DUTY_PING, duty_role="sos")
    assert outcome_problems(zone) == []


def test_outcome_problems_stub_link_missing_channel_and_template():
    zone = Zone(outcome_type=ZoneOutcomeType.STUB_LINK)
    assert outcome_problems(zone) != []


def test_outcome_problems_stub_link_ok_with_channel():
    zone = Zone(outcome_type=ZoneOutcomeType.STUB_LINK, target_channel_id="C1")
    assert outcome_problems(zone) == []


def test_outcome_problems_suggest_missing_template():
    zone = Zone(outcome_type=ZoneOutcomeType.SUGGEST)
    assert outcome_problems(zone) != []
