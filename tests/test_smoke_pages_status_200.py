"""Final smoke check: key admin pages return 200.

Not a permanent regression test for specific markup — just a broad sweep
over routes to catch a 500 from a template/reverse typo. Kept in the suite —
cheap, and catches future routing regressions.
"""

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

from core.models import (
    DutyCalendar,
    IntakePath,
    IntakeTemplate,
    Request,
    RequestStatus,
    Team,
    Zone,
    ZoneOutcomeType,
)

pytestmark = pytest.mark.django_db


def test_all_key_admin_pages_return_200():
    su = User.objects.create_superuser("smoke", "smoke@example.org", "x")
    team = Team.objects.create(
        trigger="it", internal_channel_id="C_IT", created_by="t"
    )
    cal = DutyCalendar.objects.create(
        team=team, name="Осн.", calendar_id="c@x", is_active=True, is_default=True
    )
    zone = Zone.objects.create(
        team=team, name="HR", is_active=True, duty_calendar=cal
    )
    intake_path = IntakePath.objects.create(team=team, name="Вопрос")
    intake_template = IntakeTemplate.objects.create(
        team=team, key="stub", text="see {channel_link}"
    )
    intake_zone = Zone.objects.create(
        team=team,
        name="Аналитика",
        intake_path=intake_path,
        outcome_type=ZoneOutcomeType.STUB_LINK,
        template=intake_template,
    )
    req = Request.objects.create(
        team=team,
        source_channel_id="C1",
        source_root_ts="1.1",
        source_invocation_ts="1.1",
        author_user_id="U1",
        question_text="вопрос",
        status=RequestStatus.OPEN,
    )

    c = Client()
    c.force_login(su)

    urls = [
        reverse("admin:index"),
        reverse("admin:core_team_changelist"),
        reverse("admin:core_team_add"),
        reverse("admin:core_team_change", args=[team.pk]),
        reverse("admin:core_zone_changelist"),
        reverse("admin:core_zone_change", args=[zone.pk]),
        # `DutyCalendar` standalone
        # changelist was removed (duplicate editing surface, the calendar
        # now lives only in the Team form's inline, covered by the
        # `core_team_change` line above) + the unified "Duty" page.
        reverse("admin:duty_page"),
        reverse("admin:core_request_changelist"),
        reverse("admin:core_request_change", args=[req.pk]),
        reverse("admin:analytics_team_load"),
        reverse("admin:analytics_member_load"),
        # The intake branching — new admin sections + tree preview.
        reverse("admin:core_intakepath_changelist"),
        reverse("admin:core_intakepath_change", args=[intake_path.pk]),
        reverse("admin:core_intaketemplate_changelist"),
        reverse("admin:core_intaketemplate_change", args=[intake_template.pk]),
        reverse("admin:core_intakeoutcomelog_changelist"),
        reverse("admin:core_zone_change", args=[intake_zone.pk]),
        reverse("admin:intake_tree") + f"?team={team.id}",
        # The "Employee's-eye view" tab.
        reverse("admin:intake_tree") + f"?team={team.id}&tab=preview",
        # Import the scheme from a spreadsheet.
        reverse("admin:intake_schema_import"),
        reverse("admin:intake_schema_import_example"),
    ]
    for url in urls:
        resp = c.get(url)
        assert resp.status_code == 200, f"{url} -> {resp.status_code}"

    # BotSettings is a singleton: the changelist redirects to the form for
    # the single object (removes the extra click through a one-row list).
    # Check that the redirect lands on an existing change page that returns 200.
    bs_list = c.get(reverse("admin:core_botsettings_changelist"))
    assert bs_list.status_code == 302, bs_list.status_code
    assert c.get(bs_list.url).status_code == 200, bs_list.url

    # /admin/form-preview/ — redirects to the "Request scheme"
    # (?tab=preview), not a separate page (see dashboards.form_preview_view).
    fp = c.get(reverse("admin:form_preview") + f"?team={team.id}")
    assert fp.status_code == 302, fp.status_code
    assert c.get(fp.url).status_code == 200, fp.url
