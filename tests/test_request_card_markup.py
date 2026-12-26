"""Request cards must not escape Slack's source markup a second time."""

from unittest.mock import MagicMock

import pytest
from django.utils.translation import override

from bolt.blocks import internal_post
from bolt.handlers import edits
from core.models import Request, RequestStatus, Team


pytestmark = pytest.mark.django_db

SOURCE = (
    "Please check the report.\n"
    "&gt; *Review the monthly report.*\n&gt;\n"
    "&gt; <https://example.com/report|Booking report>\n"
    "R&amp;D &lt;literal&gt; &lt;!channel&gt;\n"
    "<@UCOLLEAGUE|Colleague> <!channel> <!subteam^S123ABC|@support>"
)
EXPECTED = (
    "> Please check the report.\n"
    "&gt; *Review the monthly report.*\n&gt;\n"
    "&gt; <https://example.com/report|Booking report>\n"
    "R&amp;D &lt;literal&gt; &lt;!channel&gt;\n"
    "<https://slack.com/team/UCOLLEAGUE|Colleague> @channel @support"
)


@pytest.fixture
def request_card(settings, monkeypatch):
    from core import slack_deeplinks

    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    monkeypatch.setattr(slack_deeplinks, "TEAM_ID", "")
    monkeypatch.setattr(slack_deeplinks, "WORKSPACE_DOMAIN", "slack.com")
    team = Team.objects.create(
        trigger="markup", internal_channel_id="C_INTERNAL", created_by="test",
        language="en",
    )
    return Request.objects.create(
        team=team, source_channel_id="C_SOURCE", source_root_ts="100.0",
        source_invocation_ts="100.0", internal_thread_ts="200.0",
        author_user_id="U_AUTHOR", question_text=SOURCE,
    )


@pytest.mark.parametrize("status", [RequestStatus.OPEN, RequestStatus.ANSWERED, RequestStatus.CLOSED])
def test_card_lifecycle_preserves_source_markup_without_pings(request_card, status):
    """All status updates rebuild the question; none may double-escape its quotes."""
    request_card.status = status
    body = internal_post.build(request_card)[2]["text"]["text"]
    assert body == EXPECTED


def test_source_root_edit_updates_card_without_double_escaping(request_card):
    """Evidence: root edits persist Slack wire text then rebuild the real card payload."""
    request_card.question_text = "old question"
    request_card.save(update_fields=["question_text"])
    client = MagicMock()
    edits.handle_message_changed({
        "channel": "C_SOURCE",
        "message": {"ts": "100.0", "user": "U_AUTHOR", "text": SOURCE},
        "previous_message": {"text": "old question"},
    }, client)
    request_card.refresh_from_db()
    assert request_card.question_text == SOURCE
    payload = client.chat_update.call_args.kwargs
    assert payload["channel"] == "C_INTERNAL"
    assert payload["ts"] == "200.0"
    assert payload["blocks"][2]["text"]["text"] == EXPECTED


def test_initial_create_posts_source_markup_without_double_escaping(request_card, monkeypatch):
    """The initial create pipeline must deliver the same safe markup as later edits."""
    from bolt.handlers import create_request
    from core.models import RequestUrgency
    from core.services.slack_profile import SlackAuthorProfile

    team = request_card.team
    request_card.delete()
    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *a, **k: None)
    monkeypatch.setattr(
        create_request, "fetch_author_profile", lambda *a, **k: SlackAuthorProfile("Author", "")
    )
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.0"}
    create_request._process_create(
        client, team,
        {"channel": "C_SOURCE", "thread_ts": "100.0", "invocation_ts": "100.0",
         "author": "U_AUTHOR", "team_id": team.id},
        None, RequestUrgency.NORMAL, SOURCE,
    )
    req = Request.objects.get(team=team)
    assert req.question_text == SOURCE
    assert req.internal_thread_ts == "200.0"
    assert client.chat_postMessage.call_args_list[0].kwargs["blocks"][2]["text"]["text"] == EXPECTED


def test_card_keeps_raw_modal_formatting_and_defuses_raw_mentions(request_card):
    """Plain modal input also reaches this builder, so raw brackets must stay inert."""
    request_card.question_text = "> *quote*\n3 < 5 & 7 > 4 <!here> <@UCOLLEAGUE>"
    body = internal_post.build(request_card)[2]["text"]["text"]
    assert "&gt; *quote*" in body
    assert "3 &lt; 5 &" in body
    assert "<!here>" not in body
    assert "<@UCOLLEAGUE>" not in body


def test_long_card_has_a_visible_truncation_marker_and_fits_slack(request_card):
    """Long pasted quotes must retain their syntax and point at the full source."""
    request_card.question_text = "&gt; paragraph\n" * 400
    with override("en"):
        body = internal_post.build(request_card)[2]["text"]["text"]
    assert "&amp;gt;" not in body
    assert len(body) <= 3000
    assert body.endswith(" … (text truncated, full text in the source thread)")


@pytest.mark.parametrize(
    "wire,plain",
    [
        ("&gt; *quote*\nR&amp;D &lt;tag&gt;", "> *quote*\nR&D <tag>"),
        ("literal &amp;amp; &amp;lt; &amp;gt; &#62; &quot;", "literal &amp; &lt; &gt; &#62; &quot;"),
        ("<https://example.com/report|Report> &lt;!channel&gt;", "<https://example.com/report|Report> <!channel>"),
        (
            "<https://example.com|A &gt; B> &amp;amp;",
            "<https://example.com|A &gt; B> &amp;",
        ),
    ],
)
def test_details_prefill_decodes_only_one_layer_of_slack_entities(wire, plain):
    """A plain input needs source entities decoded once, without HTML-wide unescaping."""
    from bolt.blocks import request_modal
    from bolt.constants import CREATE_DETAILS_BLOCK

    view = request_modal.build([], wire, "metadata")
    details = next(b for b in view["blocks"] if b.get("block_id") == CREATE_DETAILS_BLOCK)
    assert details["element"]["initial_value"] == plain


@pytest.mark.parametrize(
    "raw,canonical",
    [
        ("literal &amp; &lt; &gt;", "literal &amp;amp; &amp;lt; &amp;gt;"),
        (
            "> *quote*\nR&D <tag> <https://example.com/report|Report> <!channel> <@UCOLLEAGUE>",
            "&gt; *quote*\nR&amp;D &lt;tag&gt; <https://example.com/report|Report> "
            "&lt;!channel&gt; &lt;@UCOLLEAGUE&gt;",
        ),
        (
            "<https://example.com/?q=&amp;|literal &amp;>",
            "<https://example.com/?q=&amp;|literal &amp;>",
        ),
        (
            "<https://example.com|A &gt; B> <https://example.com/second|C &lt; D>",
            "<https://example.com|A &gt; B> <https://example.com/second|C &lt; D>",
        ),
        ("", "&gt; *source* &amp; unchanged"),
    ],
)
def test_real_create_submit_stores_plain_details_as_slack_text(request_card, monkeypatch, raw, canonical):
    """Plain entities stay literal; explicit Slack links keep their existing wire semantics."""
    from bolt.constants import CREATE_DETAILS_ACTION, CREATE_DETAILS_BLOCK
    from bolt.blocks import request_modal
    from bolt.handlers import create_request
    from core.services.payload import encode_payload
    from core.services.slack_profile import SlackAuthorProfile

    team = request_card.team
    request_card.delete()
    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *a, **k: None)
    monkeypatch.setattr(
        create_request, "fetch_author_profile", lambda *a, **k: SlackAuthorProfile("Author", "")
    )
    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "200.0"}
    metadata = encode_payload({
        "team_id": team.id, "channel": "C_SOURCE", "thread_ts": "100.0",
        "invocation_ts": "100.0", "author": "U_AUTHOR", "tail": canonical,
    })
    view = request_modal.build([], canonical, metadata)
    details = next(b for b in view["blocks"] if b.get("block_id") == CREATE_DETAILS_BLOCK)
    if raw:
        assert details["element"]["initial_value"] == raw
    # Empty Details deliberately exercises the source-wire fallback instead.
    view["state"] = {"values": {CREATE_DETAILS_BLOCK: {CREATE_DETAILS_ACTION: {"value": raw}}}}
    ack = MagicMock()
    create_request.handle_create_submit(ack, {}, view, client)
    req = Request.objects.get(team=team)
    assert req.question_text == canonical
    body = client.chat_postMessage.call_args_list[0].kwargs["blocks"][2]["text"]["text"]
    assert body == "> " + canonical
    assert "<!channel>" not in body
    assert "<@UCOLLEAGUE>" not in body


def test_wizard_details_draft_roundtrip_preserves_literal_entities():
    """Back stores canonical tail; reopening must decode only that added layer."""
    from bolt.blocks import request_modal
    from bolt.constants import CREATE_DETAILS_ACTION, CREATE_DETAILS_BLOCK
    from bolt.handlers import create_request

    plain = "literal &amp;\n> *quote* <https://example.com/?q=&amp;|literal &amp;> <!here>"
    view = {"state": {"values": {CREATE_DETAILS_BLOCK: {CREATE_DETAILS_ACTION: {"value": plain}}}}}
    draft = create_request._draft_payload_from_view(view, {"tail": "old source"})
    assert draft["tail"] == (
        "literal &amp;amp;\n&gt; *quote* <https://example.com/?q=&amp;|literal &amp;> &lt;!here&gt;"
    )
    reopened = request_modal.build([], draft["tail"], "metadata")
    details = next(b for b in reopened["blocks"] if b.get("block_id") == CREATE_DETAILS_BLOCK)
    assert details["element"]["initial_value"] == plain
