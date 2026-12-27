"""Contracts for the two-level intake decision model and its outcomes.

`IntakePath` selects the first level, `Zone` describes the second level and
terminal behavior, `IntakeTemplate` stores message templates, and
`IntakeOutcomeLog` records immediate outcomes that do not create a request.
"""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import (
    IntakeOutcomeLog,
    IntakePath,
    IntakeTemplate,
    Team,
    Zone,
    ZoneOutcomeType,
)
from core.services.intake import (
    MAX_MODAL_TITLE_LENGTH,
    MAX_OPTION_TEXT_LENGTH,
    MAX_TEMPLATE_TEXT_LENGTH,
    resolve_outcome,
)

pytestmark = pytest.mark.django_db


def _team(trigger="qa", **kw):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t", **kw
    )


def _path(team, name="Сообщить о проблеме", **kw):
    return IntakePath.objects.create(team=team, name=name, **kw)


def _template(team, key="tmpl", text="see {channel_link}", **kw):
    return IntakeTemplate.objects.create(team=team, key=key, text=text, **kw)


def _zone(team, name="Баг", **kw):
    return Zone.objects.create(team=team, name=name, **kw)


def test_intake_path_unique_per_team_name():
    t = _team()
    _path(t, name="Проблема")
    with pytest.raises(IntegrityError):
        IntakePath.objects.create(team=t, name="Проблема")


def test_intake_path_same_name_allowed_across_teams():
    t1, t2 = _team("a"), _team("b")
    _path(t1, name="Проблема")
    # The same name is valid because uniqueness is scoped by team.
    IntakePath.objects.create(team=t2, name="Проблема")


def test_zone_default_outcome_type_is_mirror():
    z = _zone(_team())
    assert z.outcome_type == ZoneOutcomeType.MIRROR


def test_zone_clean_rejects_cross_team_intake_path():
    t1, t2 = _team("a"), _team("b")
    foreign_path = _path(t2)
    z = Zone(team=t1, name="z", intake_path=foreign_path)
    with pytest.raises(ValidationError):
        z.clean()


def test_zone_clean_rejects_cross_team_template():
    t1, t2 = _team("a"), _team("b")
    foreign_template = _template(t2)
    z = Zone(team=t1, name="z", template=foreign_template, outcome_type=ZoneOutcomeType.SUGGEST)
    with pytest.raises(ValidationError):
        z.clean()


def test_zone_mirror_needs_no_extra_fields():
    z = Zone(team=_team(), name="z", outcome_type=ZoneOutcomeType.MIRROR)
    z.clean()  # no extra fields are required


def test_zone_stub_link_requires_channel():
    z = Zone(team=_team(), name="z", outcome_type=ZoneOutcomeType.STUB_LINK)
    with pytest.raises(ValidationError):
        z.clean()


def test_zone_stub_link_ok_with_target_channel():
    z = Zone(
        team=_team(), name="z", outcome_type=ZoneOutcomeType.STUB_LINK,
        target_channel_id="C123ANALYTICS",
    )
    z.clean()


def test_channel_placeholder_cannot_supply_a_missing_target():
    t = _team()
    tmpl = _template(t, text="see {channel_link} for details")
    z = Zone(team=t, name="z", outcome_type=ZoneOutcomeType.STUB_LINK, template=tmpl)
    with pytest.raises(ValidationError):
        z.clean()
    z.target_channel_id = "C123"
    z.clean()


def test_zone_duty_ping_requires_duty_role():
    z = Zone(team=_team(), name="z", outcome_type=ZoneOutcomeType.DUTY_PING)
    with pytest.raises(ValidationError):
        z.clean()


def test_zone_duty_ping_ok_with_role():
    z = Zone(team=_team(), name="z", outcome_type=ZoneOutcomeType.DUTY_PING, duty_role="sos")
    z.clean()


def test_zone_suggest_requires_template():
    z = Zone(team=_team(), name="z", outcome_type=ZoneOutcomeType.SUGGEST)
    with pytest.raises(ValidationError):
        z.clean()


def test_zone_suggest_ok_with_template():
    t = _team()
    tmpl = _template(t, text="board: see the shared doc")
    z = Zone(team=t, name="z", outcome_type=ZoneOutcomeType.SUGGEST, template=tmpl)
    z.clean()


def test_intake_template_clean_rejects_unknown_placeholder():
    tmpl = IntakeTemplate(team=_team(), key="k", text="hello {typo}")
    with pytest.raises(ValidationError):
        tmpl.clean()


def test_intake_template_clean_rejects_links_placeholder():
    # `{links}` is intentionally unsupported because no runtime data source
    # can supply its value.
    tmpl = IntakeTemplate(team=_team(), key="k", text="board: {links}")
    with pytest.raises(ValidationError):
        tmpl.clean()


def test_intake_template_clean_accepts_known_placeholders():
    tmpl = IntakeTemplate(
        team=_team(),
        key="k",
        text="{duty_mention} {channel_link} {user}",
    )
    tmpl.clean()  # all placeholders have runtime sources


def test_intake_template_unique_per_team_key():
    t = _team()
    _template(t, key="dup")
    with pytest.raises(IntegrityError):
        IntakeTemplate.objects.create(team=t, key="dup", text="x")


def test_intake_path_name_at_option_limit_is_ok():
    p = IntakePath(
        team=_team(), name="A" * MAX_OPTION_TEXT_LENGTH, outcome_type=ZoneOutcomeType.MIRROR
    )
    p.clean()  # exactly at the supported boundary


def test_intake_path_name_over_option_limit_rejected():
    p = IntakePath(
        team=_team(), name="A" * (MAX_OPTION_TEXT_LENGTH + 1), outcome_type=ZoneOutcomeType.MIRROR
    )
    with pytest.raises(ValidationError):
        p.clean()


def test_intake_path_description_over_option_limit_rejected():
    p = IntakePath(
        team=_team(),
        name="ok",
        outcome_type=ZoneOutcomeType.MIRROR,
        description="D" * (MAX_OPTION_TEXT_LENGTH + 1),
    )
    with pytest.raises(ValidationError):
        p.clean()


def test_intake_path_name_over_title_limit_rejected_when_no_direct_outcome():
    # A path without a direct outcome advances to the zone step, where its name
    # is also used as a modal title and must satisfy the tighter title limit.
    p = IntakePath(team=_team(), name="A" * (MAX_MODAL_TITLE_LENGTH + 1))
    with pytest.raises(ValidationError):
        p.clean()


def test_intake_path_name_at_title_limit_is_ok_when_no_direct_outcome():
    p = IntakePath(team=_team(), name="A" * MAX_MODAL_TITLE_LENGTH)
    p.clean()  # exactly at the supported boundary


def test_intake_path_name_over_title_limit_ok_with_direct_outcome():
    # A direct outcome never renders the zone-step title, so only the wider
    # option-text limit applies.
    p = IntakePath(
        team=_team(),
        name="A" * (MAX_MODAL_TITLE_LENGTH + 1),
        outcome_type=ZoneOutcomeType.MIRROR,
    )
    p.clean()  # the title-only boundary does not apply


def test_zone_name_at_option_limit_is_ok():
    z = Zone(team=_team(), name="A" * MAX_OPTION_TEXT_LENGTH)
    z.clean()  # exactly at the supported boundary


def test_zone_name_over_option_limit_rejected():
    z = Zone(team=_team(), name="A" * (MAX_OPTION_TEXT_LENGTH + 1))
    with pytest.raises(ValidationError):
        z.clean()


def test_zone_description_at_option_limit_is_ok():
    z = Zone(team=_team(), name="z", description="D" * MAX_OPTION_TEXT_LENGTH)
    z.clean()  # exactly at the supported boundary


def test_zone_description_over_option_limit_rejected():
    z = Zone(team=_team(), name="z", description="D" * (MAX_OPTION_TEXT_LENGTH + 1))
    with pytest.raises(ValidationError):
        z.clean()


def test_intake_template_text_at_limit_is_ok():
    tmpl = IntakeTemplate(team=_team(), key="k", text="A" * MAX_TEMPLATE_TEXT_LENGTH)
    tmpl.clean()  # exactly at the supported boundary


def test_intake_template_text_over_limit_rejected():
    tmpl = IntakeTemplate(team=_team(), key="k", text="A" * (MAX_TEMPLATE_TEXT_LENGTH + 1))
    with pytest.raises(ValidationError):
        tmpl.clean()


def test_intake_outcome_log_orders_newest_first():
    t = _team()
    older = IntakeOutcomeLog.objects.create(
        team=t, outcome_type=ZoneOutcomeType.STUB_LINK, slack_user_id="U1"
    )
    newer = IntakeOutcomeLog.objects.create(
        team=t, outcome_type=ZoneOutcomeType.DUTY_PING, slack_user_id="U2"
    )
    assert list(IntakeOutcomeLog.objects.filter(team=t)) == [newer, older]


def test_intake_outcome_log_survives_zone_deletion():
    t = _team()
    z = _zone(t)
    log = IntakeOutcomeLog.objects.create(
        team=t, zone=z, outcome_type=ZoneOutcomeType.DUTY_PING, slack_user_id="U1"
    )
    z.delete()
    log.refresh_from_db()
    assert log.zone_id is None


def test_intake_outcome_log_survives_intake_path_deletion():
    t = _team()
    p = _path(t)
    log = IntakeOutcomeLog.objects.create(
        team=t, intake_path=p, outcome_type=ZoneOutcomeType.STUB_LINK, slack_user_id="U1"
    )
    p.delete()
    log.refresh_from_db()
    assert log.intake_path_id is None


def test_resolve_outcome_mirror_has_no_template_text():
    z = _zone(_team(), outcome_type=ZoneOutcomeType.MIRROR)
    outcome = resolve_outcome(z)
    assert outcome.outcome_type == ZoneOutcomeType.MIRROR
    assert outcome.template_text == ""


def test_resolve_outcome_reads_template_text():
    t = _team()
    tmpl = _template(t, text="see {channel_link}")
    z = _zone(t, outcome_type=ZoneOutcomeType.STUB_LINK, template=tmpl)
    outcome = resolve_outcome(z)
    assert outcome.template_text == "see {channel_link}"


def test_resolve_outcome_reads_duty_role_and_channel():
    t = _team()
    z = _zone(
        t,
        outcome_type=ZoneOutcomeType.DUTY_PING,
        duty_role="sos",
        target_channel_id="C_X",
    )
    outcome = resolve_outcome(z)
    assert outcome.duty_role == "sos"
    assert outcome.target_channel_id == "C_X"
