from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from django.utils import timezone

from bolt.handlers import answer
from core.models import Request, RequestStatus, Team

pytestmark = pytest.mark.django_db


def _team():
    return Team.objects.create(
        trigger="qa", internal_channel_id="C_INT", created_by="t"
    )


def _request(team):
    return Request.objects.create(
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


def _body(req):
    return {
        "trigger_id": "TRIG1",
        "user": {"id": "U_RESP"},
        "actions": [{"value": str(req.id)}],
    }


def test_modal_opens_before_scanning_attachments(monkeypatch):
    """views_open must happen BEFORE scanning the thread — otherwise trigger_id
    expires on long threads and the modal fails to open on the first try."""
    team = _team()
    req = _request(team)
    calls: list[str] = []

    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)

    def _scan(*a, **k):
        calls.append("scan")
        return []

    monkeypatch.setattr(answer, "collect_thread_image_files", _scan)

    client = MagicMock()
    client.views_open.side_effect = lambda **kw: (
        calls.append("views_open"),
        {"view": {"id": "V1"}},
    )[1]
    client.views_update.side_effect = lambda **kw: calls.append("views_update")

    answer.handle_answer_button(MagicMock(), _body(req), client)

    assert calls, "Expected at least one API call."
    assert calls[0] == "views_open", f"Unexpected order of API calls {calls}"
    assert "scan" in calls, "Attachments still need to be scanned."


def test_modal_updated_with_attachments_after_open(monkeypatch):
    """Found attachments are loaded into the already-open modal via views_update."""
    team = _team()
    req = _request(team)

    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(
        answer,
        "collect_thread_image_files",
        lambda *a, **k: [{"id": "F1", "name": "shot.png", "mimetype": "image/png"}],
    )

    client = MagicMock()
    client.views_open.return_value = {"view": {"id": "V1"}}

    answer.handle_answer_button(MagicMock(), _body(req), client)

    client.views_update.assert_called_once()
    assert client.views_update.call_args.kwargs["view_id"] == "V1"


def test_no_views_update_when_no_attachments(monkeypatch):
    """Empty thread — don't make a redundant Slack call."""
    team = _team()
    req = _request(team)

    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)
    monkeypatch.setattr(answer, "collect_thread_image_files", lambda *a, **k: [])

    client = MagicMock()
    client.views_open.return_value = {"view": {"id": "V1"}}

    answer.handle_answer_button(MagicMock(), _body(req), client)

    client.views_update.assert_not_called()
