"""Formatting in the answer form: rich_text → Slack mrkdwn.

Feature request: could the bot's answer form support text formatting — e.g.
embedding a link so people can jump straight to the right channel, plus
emoji? `plain_text_input` can't do that; `rich_text_input` gives Slack's
native editor, but returns a structure, not a string. We convert that
structure to mrkdwn — the rest of the path (storage, posting, mirror,
analytics) stays unchanged, and links come out as `<url|label>`, which
`escape_slack_text` preserves.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from core.models import Request, RequestStatus, Team
from core.services.rich_text import rich_text_to_mrkdwn


def _doc(*elements):
    return {"type": "rich_text", "elements": list(elements)}


def _section(*els):
    return {"type": "rich_text_section", "elements": list(els)}


def test_plain_text():
    assert rich_text_to_mrkdwn(_doc(_section({"type": "text", "text": "привет"}))) == "привет"


def test_link_becomes_slack_link_with_label():
    doc = _doc(_section({"type": "link", "url": "https://x.com/a", "text": "тут"}))
    assert rich_text_to_mrkdwn(doc) == "<https://x.com/a|тут>"


def test_link_without_label_keeps_url():
    doc = _doc(_section({"type": "link", "url": "https://x.com/a"}))
    assert rich_text_to_mrkdwn(doc) == "<https://x.com/a>"


def test_emoji_rendered_as_shortcode():
    doc = _doc(_section({"type": "emoji", "name": "meow_puffy_shy"}))
    assert rich_text_to_mrkdwn(doc) == ":meow_puffy_shy:"


def test_channel_and_user_mentions():
    doc = _doc(
        _section(
            {"type": "channel", "channel_id": "C123"},
            {"type": "text", "text": " "},
            {"type": "user", "user_id": "U456"},
        )
    )
    assert rich_text_to_mrkdwn(doc) == "<#C123> <@U456>"


def test_text_styles():
    doc = _doc(
        _section(
            {"type": "text", "text": "жирный", "style": {"bold": True}},
            {"type": "text", "text": " и "},
            {"type": "text", "text": "курсив", "style": {"italic": True}},
            {"type": "text", "text": " и "},
            {"type": "text", "text": "код", "style": {"code": True}},
        )
    )
    assert rich_text_to_mrkdwn(doc) == "*жирный* и _курсив_ и `код`"


def test_bullet_list():
    doc = _doc(
        {
            "type": "rich_text_list",
            "style": "bullet",
            "elements": [
                _section({"type": "text", "text": "раз"}),
                _section({"type": "text", "text": "два"}),
            ],
        }
    )
    assert rich_text_to_mrkdwn(doc) == "• раз\n• два"


def test_ordered_list():
    doc = _doc(
        {
            "type": "rich_text_list",
            "style": "ordered",
            "elements": [
                _section({"type": "text", "text": "раз"}),
                _section({"type": "text", "text": "два"}),
            ],
        }
    )
    assert rich_text_to_mrkdwn(doc) == "1. раз\n2. два"


def test_quote_and_preformatted():
    doc = _doc(
        {"type": "rich_text_quote", "elements": [{"type": "text", "text": "цитата"}]},
        {"type": "rich_text_preformatted", "elements": [{"type": "text", "text": "code()"}]},
    )
    assert rich_text_to_mrkdwn(doc) == "> цитата\n```\ncode()\n```"


def test_multiline_sections_keep_newlines():
    doc = _doc(
        _section({"type": "text", "text": "первая\nвторая"}),
    )
    assert rich_text_to_mrkdwn(doc) == "первая\nвторая"


def test_empty_and_none_are_safe():
    assert rich_text_to_mrkdwn(None) == ""
    assert rich_text_to_mrkdwn({}) == ""
    assert rich_text_to_mrkdwn(_doc()) == ""


def test_unknown_element_does_not_crash():
    doc = _doc(_section({"type": "totally_new_thing", "text": "x"}))
    assert isinstance(rich_text_to_mrkdwn(doc), str)


@pytest.mark.django_db
def test_answer_submit_reads_rich_text_value(monkeypatch):
    """End-to-end: the modal returns rich_text_value → mrkdwn with a link and
    an emoji lands in the source thread (not a raw structure, not an empty answer)."""
    from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK
    from bolt.handlers import answer
    from core.services.payload import encode_payload

    team = Team.objects.create(trigger="qa", internal_channel_id="C_INT", created_by="t")
    req = Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="100.0",
        source_invocation_ts="100.0",
        internal_thread_ts="200.0",
        author_user_id="U_AUTH",
        author_name="Автор",
        question_text="вопрос",
        status=RequestStatus.OPEN,
        last_activity_at=timezone.now(),
    )
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "sync_internal_card_reactions", lambda *a, **k: None)

    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "300.0", "ok": True}

    view = {
        "id": "V1",
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
        "state": {
            "values": {
                ANSWER_TEXT_BLOCK: {
                    ANSWER_TEXT_ACTION: {
                        "rich_text_value": {
                            "type": "rich_text",
                            "elements": [
                                {
                                    "type": "rich_text_section",
                                    "elements": [
                                        {"type": "text", "text": "смотри "},
                                        {
                                            "type": "link",
                                            "url": "https://x.com/a",
                                            "text": "канал",
                                        },
                                        {"type": "emoji", "name": "tada"},
                                    ],
                                }
                            ],
                        }
                    }
                }
            }
        },
    }

    answer.handle_answer_submit(MagicMock(), {"user": {"id": "U_RESP"}}, view, client)

    posts = [
        c for c in client.chat_postMessage.call_args_list
        if c.kwargs.get("channel") == "C_SRC"
    ]
    assert posts, "Send the answer to the original thread."
    body = posts[0].kwargs["text"]
    assert "<https://x.com/a|канал>" in body, f"Missing link {body}"
    assert ":tada:" in body
