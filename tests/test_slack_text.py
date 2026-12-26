import pytest

from core.services.slack_text import escape_slack_text, truncate


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("<!channel>", "&lt;!channel&gt;"),
        ("<!here>", "&lt;!here&gt;"),
        ("<!everyone>", "&lt;!everyone&gt;"),
        ("<@U12345678>", "&lt;@U12345678&gt;"),
        ("a & b", "a &amp; b"),
        ("plain text", "plain text"),
        ("<a> & <b>", "&lt;a&gt; &amp; &lt;b&gt;"),
        ("", ""),
        (None, ""),
    ],
)
def test_escape_slack_text(raw, expected):
    assert escape_slack_text(raw) == expected


def test_escape_neutralizes_mass_ping():
    # Key check: after escaping there's no "bare" control sequence left.
    out = escape_slack_text("Hello <!channel> please")
    assert "<!channel>" not in out
    assert "&lt;!channel&gt;" in out


# escape used to break valid Slack links <url|text> — in the mirror they
# showed up as raw markup instead of clickable. Links are preserved,
# dangerous entities (pings) are still neutralized.
@pytest.mark.parametrize(
    "raw,expected",
    [
        # a valid link with a caption — preserved as-is
        ("<https://x.com/a|тут>", "<https://x.com/a|тут>"),
        # a link without a caption
        ("<https://x.com/a>", "<https://x.com/a>"),
        ("<http://x.com>", "<http://x.com>"),
        ("<mailto:a@example.org|почта>", "<mailto:a@example.org|почта>"),
        # a channel link — not a ping, preserved
        ("<#C123|general>", "<#C123|general>"),
        # & inside a url is not escaped (Slack expects a raw url inside <...>)
        ("<https://x.com?a=1&b=2|л>", "<https://x.com?a=1&b=2|л>"),
        # mixed: link preserved, broadcast neutralized
        (
            "смотри <https://x.com|тут> и <!here>",
            "смотри <https://x.com|тут> и &lt;!here&gt;",
        ),
        # a mention next to a link: mention neutralized, link intact
        (
            "<@U1> глянь <https://x.com|это>",
            "&lt;@U1&gt; глянь <https://x.com|это>",
        ),
    ],
)
def test_escape_preserves_valid_links(raw, expected):
    assert escape_slack_text(raw) == expected


def test_ampersand_escaped_first():
    # & must be escaped first, otherwise it would get double-escaped.
    assert escape_slack_text("&lt;") == "&amp;lt;"


def test_truncate_short_text_unchanged():
    # Text shorter than the limit is returned unmarked.
    assert truncate("hello", 10) == "hello"


def test_truncate_exact_limit_unchanged():
    assert truncate("hello", 5) == "hello"


def test_truncate_appends_marker_and_respects_limit():
    out = truncate("abcdefghij", 5)
    assert out.endswith("…")
    assert len(out) == 5


def test_truncate_custom_suffix_fits_within_limit():
    suffix = " … (обрезано)"
    out = truncate("x" * 100, 20, suffix=suffix)
    assert out.endswith(suffix)
    assert len(out) == 20
    assert out.startswith("x")


def test_truncate_suffix_longer_than_limit():
    # Degenerate case: suffix longer than the limit — must not go into a negative slice.
    out = truncate("abcdef", 2, suffix="…………")
    assert len(out) <= len("…………")
