import re
from unittest.mock import patch

import pytest

from core.services.trigger_parser import (
    is_mirrorable_message,
    is_processable_message,
    parse_mention,
    parse_trigger_any,
)


@pytest.mark.parametrize(
    "text,expected_trigger,expected_tail",
    [
        ("!helpdesk", "helpdesk", ""),
        ("!helpdesk  ", "helpdesk", ""),
        ("!HelpDesk", "helpdesk", ""),
        ("!hd что с биллингом?", "hd", "что с биллингом?"),
        ("   !hd     текст    ", "hd", "текст"),
        ("!my_team-v2 halp", "my_team-v2", "halp"),
    ],
)
def test_parse_trigger_any_ok(text, expected_trigger, expected_tail):
    parsed = parse_trigger_any(text, ["!"])
    assert parsed is not None
    assert parsed.trigger == expected_trigger
    assert parsed.tail == expected_tail


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "hello",
        "!",
        "!ok!",
    ],
)
def test_parse_trigger_any_rejects(text):
    assert parse_trigger_any(text, ["!"]) is None


def test_is_processable_accepts_plain_message():
    event = {"text": "!helpdesk", "user": "U1", "ts": "1.0"}
    assert is_processable_message(event)


def test_is_processable_skips_bot():
    event = {"text": "!helpdesk", "bot_id": "B1"}
    assert not is_processable_message(event)


def test_is_processable_skips_edit():
    event = {"text": "!helpdesk", "subtype": "message_changed"}
    assert not is_processable_message(event)


def test_is_processable_accepts_thread_broadcast():
    event = {"text": "!helpdesk", "user": "U1", "subtype": "thread_broadcast"}
    assert is_processable_message(event)


# --- Direct messages are excluded; the bot handles channels only. ---------- #
def test_is_processable_skips_im():
    event = {"text": "!helpdesk", "user": "U1", "ts": "1.0", "channel_type": "im"}
    assert not is_processable_message(event)


def test_is_processable_skips_mpim():
    event = {"text": "!helpdesk", "user": "U1", "ts": "1.0", "channel_type": "mpim"}
    assert not is_processable_message(event)


def test_is_processable_accepts_public_channel():
    event = {"text": "!helpdesk", "user": "U1", "ts": "1.0", "channel_type": "channel"}
    assert is_processable_message(event)


def test_is_processable_accepts_private_channel():
    event = {"text": "!helpdesk", "user": "U1", "ts": "1.0", "channel_type": "group"}
    assert is_processable_message(event)


@pytest.mark.parametrize(
    "text,prefix,expected_trigger,expected_tail",
    [
        ("?helpdesk", "?", "helpdesk", ""),
        ("?hd halp me", "?", "hd", "halp me"),
        (".helpdesk урон", ".", "helpdesk", "урон"),
        (">hd", ">", "hd", ""),
    ],
)
def test_parse_trigger_any_custom_prefix(text, prefix, expected_trigger, expected_tail):
    parsed = parse_trigger_any(text, [prefix])
    assert parsed is not None
    assert parsed.trigger == expected_trigger
    assert parsed.tail == expected_tail


def test_parse_trigger_any_respects_configured_prefix():
    # With a custom `?` prefix, `!hd` is no longer recognized.
    assert parse_trigger_any("!hd", ["?"]) is None


@pytest.mark.parametrize(
    "text,expected_trigger,expected_tail",
    [
        ("<@U08ABCDEF> helpdesk", "helpdesk", ""),
        ("<@U08ABCDEF> helpdesk что сломалось?", "helpdesk", "что сломалось?"),
        ("<@W01XYZ> HD\u00a0срочно", "hd", "срочно"),
        ("  <@U08ABCDEF>   my_team-v2 текст  ", "my_team-v2", "текст"),
    ],
)
def test_parse_mention_ok(text, expected_trigger, expected_tail):
    parsed = parse_mention(text)
    assert parsed is not None
    assert parsed.trigger == expected_trigger
    assert parsed.tail == expected_tail


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "hello <@U08ABCDEF>",
        "<@U08ABCDEF>",
        "just text no mention",
        "<@U08ABCDEF>  !",
    ],
)
def test_parse_mention_rejects(text):
    assert parse_mention(text) is None


# --- parse_trigger_any: candidate prefixes loaded from configuration. ------- #
def test_parse_trigger_any_matches_each_prefix():
    p = parse_trigger_any("?hd halp", ["!", "?"])
    assert p is not None
    assert p.trigger == "hd"
    assert p.tail == "halp"
    assert p.prefix == "?"

    p2 = parse_trigger_any("!helpdesk", ["!", "?"])
    assert p2 is not None
    assert p2.prefix == "!"


def test_parse_trigger_any_longest_prefix_wins():
    # A multi-character prefix must match before its single-character prefix.
    p = parse_trigger_any("!!hd срочно", ["!", "!!"])
    assert p is not None
    assert p.prefix == "!!"
    assert p.trigger == "hd"
    assert p.tail == "срочно"


def test_parse_trigger_any_no_match_for_foreign_prefix():
    # A prefix outside the candidate set is not recognized.
    assert parse_trigger_any("%hd", ["!", "?"]) is None


def test_parse_trigger_any_empty_prefixes():
    assert parse_trigger_any("!hd", []) is None
    assert parse_trigger_any("!hd", [""]) is None


def test_parse_trigger_any_per_team_prefix_returns_matched():
    # Simulate per-team override with global "!" and team "?" candidates.
    p = parse_trigger_any("?team вопрос", ["!", "?"])
    assert p is not None
    assert p.prefix == "?"
    assert p.trigger == "team"


# --- A trigger may appear anywhere in the text, not only at the start. ------ #
@pytest.mark.parametrize(
    "text,prefixes,expected_trigger,expected_tail,expected_prefix",
    [
        # A trigger at the start still matches.
        ("!hd текст", ["!", "?"], "hd", "текст", "!"),
        # A trigger in the middle of a sentence also matches.
        ("привет коллеги, !hd подскажите пожалуйста", ["!", "?"], "hd", "подскажите пожалуйста", "!"),
        # A trigger following a real Slack mention matches.
        ("<@U0123ABCDE> !hd вопрос по биллингу", ["!", "?"], "hd", "вопрос по биллингу", "!"),
        # Preserve the complete tail even when the trigger is not at the start.
        ("контекст: ?team помогите с доступом", ["!", "?"], "team", "помогите с доступом", "?"),
        # A trigger at the end has an empty tail.
        ("нужна помощь !hd", ["!", "?"], "hd", "", "!"),
    ],
)
def test_parse_trigger_any_matches_anywhere_in_text(
    text, prefixes, expected_trigger, expected_tail, expected_prefix
):
    """`parse_trigger_any` matches candidate triggers anywhere in a message.
    The previous regular expression was anchored to the start, so triggers in
    the middle of a sentence or after a Slack mention were not recognized.

    The parser searches with the compiled candidate-prefix expression while
    preserving the matched prefix and the full trailing text.
    """
    p = parse_trigger_any(text, prefixes)
    assert p is not None
    assert p.trigger == expected_trigger
    assert p.tail == expected_tail
    assert p.prefix == expected_prefix


def test_parse_trigger_any_foreign_prefix_mid_text_still_rejected():
    # A non-candidate prefix does not match even in the middle of a sentence.
    assert parse_trigger_any("привет, #hd текст", ["!", "?"]) is None


def test_parse_trigger_any_mid_text_regression_would_have_failed_before():
    """A mid-text trigger must not regress to start-anchored matching.
    An anchored expression would return None for this case.
    """
    p = parse_trigger_any("some noise before !hd текст после", ["!"])
    assert p is not None
    assert p.trigger == "hd"
    assert p.tail == "текст после"


def test_is_mirrorable_accepts_file_share_without_text():
    event = {
        "channel": "C1",
        "channel_type": "channel",
        "user": "U1",
        "subtype": "file_share",
        "files": [{"id": "F1", "name": "shot.png"}],
    }
    assert not is_processable_message(event)
    assert is_mirrorable_message(event)


def test_is_mirrorable_rejects_empty_message():
    event = {"channel": "C1", "channel_type": "channel", "user": "U1"}
    assert not is_mirrorable_message(event)


@pytest.mark.parametrize("prefixes", [["!"], ["!", "?"]])
def test_parse_trigger_any_compiles_regex_once_for_same_prefixes(prefixes):
    """Compile a candidate-prefix expression once and reuse it.
    Prefix sets change infrequently, so an LRU cache keyed by the sorted tuple
    avoids recompiling the expression for every message.
    """
    from core.services import trigger_parser

    trigger_parser._compile_any_prefix_regex.cache_clear()
    with patch.object(re, "compile", wraps=re.compile) as spy:
        for _ in range(5):
            p = parse_trigger_any("!hd текст", prefixes)
            assert p is not None
        assert spy.call_count == 1
