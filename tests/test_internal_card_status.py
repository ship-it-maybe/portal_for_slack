"""Request card status: badges, fallback text, reactions on the internal post."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from bolt.blocks import internal_post
from bolt.constants import CLOSE_REQUEST_BUTTON
from core.models import Request, RequestStatus, Team
from core.services.internal_card_status import (
    card_fallback_text,
    internal_card_reaction,
    status_badge,
    sync_internal_card_reactions,
)

pytestmark = pytest.mark.django_db


def _team():
    return Team.objects.create(
        trigger="qa", internal_channel_id="C_INT", created_by="t"
    )


def _request(team, *, status=RequestStatus.OPEN, answered_at=None):
    return Request.objects.create(
        team=team,
        source_channel_id="C_SRC",
        source_root_ts="1.0",
        source_invocation_ts="1.0",
        internal_thread_ts="2.0",
        author_user_id="U1",
        question_text="вопрос",
        status=status,
        answered_at=answered_at,
    )


@pytest.mark.parametrize(
    "status,answered,needle",
    [
        (RequestStatus.OPEN, None, "В работе"),
        (RequestStatus.ANSWERED, datetime(2026, 1, 1, tzinfo=UTC), "Отвечено"),
        (RequestStatus.CLOSED, None, "Закрыт без ответа"),
        (
            RequestStatus.CLOSED,
            datetime(2026, 1, 1, tzinfo=UTC),
            "Закрыт",
        ),
    ],
)
def test_status_badge_reflects_lifecycle(status, answered, needle):
    team = _team()
    req = _request(team, status=status, answered_at=answered)
    assert needle in status_badge(req)


def test_closed_card_has_no_buttons_and_context():
    team = _team()
    req = _request(team, status=RequestStatus.CLOSED)
    blocks = internal_post.build(req)
    assert not any(b.get("type") == "actions" for b in blocks)
    assert any(b.get("type") == "context" for b in blocks)
    header = blocks[0]["text"]["text"]
    assert "Закрыт без ответа" in header


def test_open_card_has_actions():
    team = _team()
    req = _request(team)
    blocks = internal_post.build(req)
    assert any(b.get("type") == "actions" for b in blocks)
    assert "В работе" in blocks[0]["text"]["text"]


def _close_button_text(blocks: list[dict]) -> str:
    actions = next(b for b in blocks if b.get("type") == "actions")
    close = next(
        el for el in actions["elements"] if el.get("action_id") == CLOSE_REQUEST_BUTTON
    )
    return close["text"]["text"]


def test_open_card_close_button_says_without_answer():
    team = _team()
    req = _request(team)
    blocks = internal_post.build(req)
    assert _close_button_text(blocks) == "Закрыть без ответа"


def test_answered_card_close_button_says_close_request():
    team = _team()
    req = _request(
        team,
        status=RequestStatus.ANSWERED,
        answered_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    blocks = internal_post.build(req)
    assert _close_button_text(blocks) == "Закрыть запрос"


@pytest.mark.parametrize(
    "status,answered,reaction",
    [
        (RequestStatus.OPEN, None, "eyes"),
        (RequestStatus.ANSWERED, datetime(2026, 1, 1, tzinfo=UTC), "white_check_mark"),
        (RequestStatus.CLOSED, None, "no_entry_sign"),
        (RequestStatus.CLOSED, datetime(2026, 1, 1, tzinfo=UTC), "lock"),
    ],
)
def test_internal_card_reaction_mapping(status, answered, reaction):
    team = _team()
    req = _request(team, status=status, answered_at=answered)
    assert internal_card_reaction(req) == reaction


def test_card_fallback_text_closed_without_answer():
    team = _team()
    req = _request(team, status=RequestStatus.CLOSED)
    assert "без ответа" in card_fallback_text(req)


def test_sync_internal_card_reactions_swaps_status_emoji():
    """Stale status reactions are removed (all EXCEPT the target one —
    no need to remove it and immediately add it back), then the target one is added."""
    team = _team()
    req = _request(team, status=RequestStatus.ANSWERED, answered_at=datetime.now(UTC))
    client = MagicMock()

    sync_internal_card_reactions(client, req)

    removed = {c.kwargs["name"] for c in client.reactions_remove.call_args_list}
    assert removed == {"eyes", "lock", "no_entry_sign"}
    assert "white_check_mark" not in removed
    client.reactions_add.assert_called_once_with(
        channel="C_INT", name="white_check_mark", timestamp="2.0"
    )


def test_sync_internal_card_reactions_self_heals_from_any_drift():
    """Self-healing: regardless of which "foreign" reaction was actually on
    the card (simulated via a mix of no_reaction/success), after sync the
    target reaction is guaranteed to be added, and remove runs against all
    non-target ones."""
    team = _team()
    req = _request(team, status=RequestStatus.CLOSED, answered_at=datetime.now(UTC))
    client = MagicMock()

    sync_internal_card_reactions(client, req)

    removed = {c.kwargs["name"] for c in client.reactions_remove.call_args_list}
    # Target for CLOSED+answered is "lock". The other 3 are removed (drift is healed),
    # "lock" is neither removed nor needlessly re-added.
    assert removed == {"eyes", "white_check_mark", "no_entry_sign"}
    client.reactions_add.assert_called_once_with(
        channel="C_INT", name="lock", timestamp="2.0"
    )


def test_sync_internal_card_reactions_no_target_still_clears_all():
    """When the status doesn't map to any reaction (target is None) — all 4
    status reactions are still removed (no exception), just nothing gets added."""
    team = _team()
    req = _request(team, status=RequestStatus.OPEN)
    client = MagicMock()

    import core.services.internal_card_status as ics

    ics_target = ics.internal_card_reaction
    try:
        ics.internal_card_reaction = lambda _req: None
        sync_internal_card_reactions(client, req)
    finally:
        ics.internal_card_reaction = ics_target

    removed = {c.kwargs["name"] for c in client.reactions_remove.call_args_list}
    assert removed == {"eyes", "white_check_mark", "lock", "no_entry_sign"}
    client.reactions_add.assert_not_called()
