"""Team settings integrity checks (team_integrity)."""

import pytest

from core.models import DutyCalendar, Team
from django.utils.translation import override
from core.services.team_integrity import check_team

pytestmark = pytest.mark.django_db


def _team(trigger="qa"):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_{trigger}", created_by="t"
    )


def test_zone_calendar_without_default_calendar_warns():
    # Direct routing: some domains have their own calendar, but the team has
    # no default calendar → domains without a calendar can't resolve a duty person.
    from core.models import Zone

    t = _team()
    cal = DutyCalendar.objects.create(team=t, name="iOS", calendar_id="ios@cal")
    Zone.objects.create(team=t, name="Мобилка", duty_calendar=cal, is_active=True)
    Zone.objects.create(team=t, name="Без календаря", is_active=True)
    with override("en"):
        msgs = [i.message for i in check_team(t)]
    assert any("set a default calendar" in m for m in msgs)


def test_team_trigger_normalized_to_lowercase_on_clean():
    t = Team(trigger="HelpDesk", internal_channel_id="C_HD", created_by="t")
    t.full_clean()
    assert t.trigger == "helpdesk"
