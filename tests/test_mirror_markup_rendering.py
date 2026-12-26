"""Preserve Slack formatting in forwarded messages."""

from __future__ import annotations

import pytest

from core.services.slack_text import escape_slack_text, render_slack_source_text


def test_blockquote_survives_mirroring():
    """`&gt;` is how Slack encodes a `>` the author typed. Re-escaping the `&`
    turns a quote into the visible characters `&gt;`."""
    out = render_slack_source_text("&gt; цитата автора")
    assert out == "&gt; цитата автора"
    # The old helper is what produced the artefact.
    assert escape_slack_text("&gt; цитата автора") == "&amp;gt; цитата автора"


def test_ampersand_entities_are_not_double_escaped():
    assert render_slack_source_text("R&amp;D и &lt;тег&gt;") == "R&amp;D и &lt;тег&gt;"


def test_labelled_user_mention_becomes_a_non_pinging_profile_link():
    out = render_slack_source_text("<@UCOLLEAGUE|Team Colleague> take a look please")
    assert "<@UCOLLEAGUE" not in out, "a live mention would ping the person again"
    assert "Team Colleague" in out
    assert "UCOLLEAGUE" in out, "the link still points at the right profile"
    assert out.endswith(" take a look please")


def test_bare_user_mention_keeps_the_id_as_the_label():
    """Without a label Slack gives us only the ID. Resolving a name here would
    mean an API call per mention inside a formatter, so the ID is the honest
    label — it is still a link, and it still does not ping."""
    out = render_slack_source_text("<@UCOLLEAGUE> посмотри")
    assert "<@UCOLLEAGUE>" not in out
    assert "UCOLLEAGUE" in out


def test_broadcast_mentions_are_defused_to_plain_text():
    """`<!channel>` mirrored verbatim is a mass ping of the internal channel."""
    for raw, shown in (("<!channel>", "@channel"), ("<!here>", "@here"),
                       ("<!everyone>", "@everyone")):
        out = render_slack_source_text(f"{raw} внимание")
        assert out == f"{shown} внимание"
        assert "<!" not in out


def test_user_group_mention_shows_its_handle_without_pinging():
    out = render_slack_source_text("<!subteam^S123ABC|@support> помогите")
    assert out == "@support помогите"


@pytest.mark.parametrize(
    "entity",
    [
        "<https://example.com/x|подпись>",
        "<https://example.com/x>",
        "<mailto:a@b.c|a@b.c>",
        "<#C_SRC|team-channel>",
    ],
)
def test_valid_links_pass_through_untouched(entity):
    assert render_slack_source_text(f"смотри {entity} тут") == f"смотри {entity} тут"


def test_unknown_entity_is_neutralised():
    out = render_slack_source_text("<weird thing> дальше")
    assert "<weird thing>" not in out
    assert "&lt;weird thing&gt;" in out


def test_empty_input():
    assert render_slack_source_text("") == ""
    assert render_slack_source_text(None) == ""
