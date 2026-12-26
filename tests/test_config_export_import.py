"""Export/import the whole configuration as one JSON blob — for moving
config between environments and for backups. Extends the `intake_import`
pattern to the whole configurable graph (`core.services.config_export`/
`config_import`) plus a superuser-only admin flow
(`core.dashboards.config_export_view` / `config_import_view`).

Covers:
- export: valid JSON, no secrets/PKs, no runtime models or
  `DutyRosterEntry`;
- round-trip: export → tear down config → import → same configuration;
- idempotency of re-import (zero duplicates);
- dry-run doesn't write to the DB, its report matches what would happen;
- an unrecognized ref blocks the whole import (not a partial one);
- a schema_version mismatch gives a clear error, not a silent failure;
- the admin flow — superuser-only, POST-only, preview before applying.
"""

from __future__ import annotations

import json

import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import (
    BotSettings,
    DutyCalendar,
    DutyMember,
    IntakePath,
    IntakeTemplate,
    Team,
    Zone,
    ZoneOutcomeType,
)
from core.services.config_export import CURRENT_SCHEMA_VERSION, build_export_payload
from core.services.config_import import (
    ConfigImportFormatError,
    ConfigSchemaVersionError,
    apply_config_import,
    parse_config_payload,
)

pytestmark = pytest.mark.django_db


def _team(trigger="qa", **kw):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t", **kw
    )


def _build_full_config(trigger="qa"):
    """One object of every model in the export scope, including a
    department (Zone.parent) — covers the whole natural-key reference graph."""
    team = _team(trigger)
    BotSettings.objects.filter(pk=1).delete()
    settings_obj = BotSettings.load()
    settings_obj.ops_alert_channel_id = "C_OPS"
    settings_obj.save()

    calendar = DutyCalendar.objects.create(
        team=team, name="Основной", calendar_id="cal@group.calendar.google.com", is_default=True
    )
    DutyMember.objects.create(team=team, slack_user_id="U_DUTY", display_name="Дежурный")
    template = IntakeTemplate.objects.create(
        team=team, key="tmpl-1", text="See {channel_link}"
    )
    path = IntakePath.objects.create(team=team, name="Вопрос", description="Общий вопрос")
    # A department (Zone.parent) is only allowed under a domain with outcome
    # MIRROR (Zone.clean() — "Departments are only available for the
    # "Create a request" outcome"), so the parent here is MIRROR, and
    # STUB_LINK (duty_calendar/template) is covered by a separate childless
    # zone.
    parent_zone = Zone.objects.create(
        team=team,
        name="Метрики",
        intake_path=path,
        outcome_type=ZoneOutcomeType.MIRROR,
        duty_calendar=calendar,
        template=template,
    )
    dept_zone = Zone.objects.create(
        team=team,
        name="Метрики/Биллинг",
        intake_path=path,
        parent=parent_zone,
        outcome_type=ZoneOutcomeType.MIRROR,
        duty_role="billing-lead",
    )
    stub_zone = Zone.objects.create(
        team=team,
        name="Аналитика",
        intake_path=path,
        outcome_type=ZoneOutcomeType.STUB_LINK,
        target_channel_id="analytics-public",
    )
    return {
        "team": team,
        "settings": settings_obj,
        "calendar": calendar,
        "template": template,
        "path": path,
        "parent_zone": parent_zone,
        "dept_zone": dept_zone,
        "stub_zone": stub_zone,
    }


def _wipe_config():
    Zone.objects.all().delete()
    IntakePath.objects.all().delete()
    IntakeTemplate.objects.all().delete()
    DutyMember.objects.all().delete()
    DutyCalendar.objects.all().delete()
    Team.objects.all().delete()
    BotSettings.objects.all().delete()


def test_export_payload_has_schema_version_and_all_model_keys():
    _build_full_config()
    payload = build_export_payload()

    assert payload["schema_version"] == CURRENT_SCHEMA_VERSION
    assert "exported_at" in payload
    for key in (
        "team",
        "bot_settings",
        "duty_calendar",
        "duty_member",
        "intake_template",
        "intake_path",
        "zone",
    ):
        assert key in payload["models"], key


def test_export_payload_is_json_serializable_round_trip():
    _build_full_config()
    payload = build_export_payload()
    text = json.dumps(payload, ensure_ascii=False)
    reparsed = json.loads(text)
    assert reparsed == payload


def test_export_contains_no_secrets_or_tokens():
    """Guard: the export contains nothing resembling Slack/DB secrets —
    neither field names nor values (in the test environment the tokens are
    deliberately fake — `xoxb-test-token`/`xapp-test-token` — they must not
    leak into the JSON even if they accidentally ended up on a config
    model)."""
    _build_full_config()
    payload = build_export_payload()
    text = json.dumps(payload, ensure_ascii=False)

    forbidden_substrings = [
        "xoxb-",
        "xoxp-",
        "xapp-",
        "SLACK_OAUTH_TOKEN",
        "SLACK_APP_TOKEN",
        "SLACK_SIGNING_TOKEN",
        "DB_PASSWORD",
        "portal_test",  # test DB_PASSWORD from conftest
    ]
    for needle in forbidden_substrings:
        assert needle not in text, f"leaked secret-like value: {needle}"

    forbidden_field_names = ["token", "secret", "password"]
    for model_name, rows in payload["models"].items():
        for row in rows:
            for key in _all_keys(row):
                lowered = key.lower()
                for bad in forbidden_field_names:
                    assert bad not in lowered, f"{model_name}.{key} looks secret-like"


def _all_keys(value) -> list[str]:
    keys: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            keys.append(k)
            keys.extend(_all_keys(v))
    elif isinstance(value, list):
        for item in value:
            keys.extend(_all_keys(item))
    return keys


def test_export_rows_have_no_pk_field():
    _build_full_config()
    payload = build_export_payload()
    for model_name, rows in payload["models"].items():
        for row in rows:
            assert "id" not in row, f"{model_name} row leaked PK"
            assert "pk" not in row, f"{model_name} row leaked PK"


def test_export_excludes_runtime_models_and_duty_roster_entry():
    """The export scope is config only; `models` has no keys for
    `Request`/`MirrorEvent`/`IntakeOutcomeLog`/`ProcessedEvent`/
    `DutyRosterEntry` (see the `config_export` module docstring)."""
    payload = build_export_payload()
    excluded = {
        "request",
        "mirror_event",
        "intake_outcome_log",
        "processed_event",
        "duty_roster_entry",
    }
    assert not (excluded & set(payload["models"].keys()))


def test_export_zone_department_parent_team_avoids_n_plus_1():
    """`_zone_ref(zone.parent)` reads `zone.parent.team.trigger` — without
    `select_related("parent__team")` that's a separate SELECT per department
    (N+1). The query count must not grow with the number of departments in
    a domain."""
    team = _team()
    domain = Zone.objects.create(
        team=team, name="Домен", outcome_type=ZoneOutcomeType.MIRROR
    )
    Zone.objects.create(
        team=team, name="Отдел 1", parent=domain, duty_role="r1",
        outcome_type=ZoneOutcomeType.MIRROR,
    )

    with CaptureQueriesContext(connection) as ctx_small:
        build_export_payload()
    small_count = len(ctx_small.captured_queries)

    for i in range(2, 6):
        Zone.objects.create(
            team=team, name=f"Отдел {i}", parent=domain, duty_role=f"r{i}",
            outcome_type=ZoneOutcomeType.MIRROR,
        )

    with CaptureQueriesContext(connection) as ctx_big:
        build_export_payload()
    big_count = len(ctx_big.captured_queries)

    assert big_count == small_count


def test_round_trip_restores_full_config():
    built = _build_full_config()
    payload = build_export_payload()
    text = json.dumps(payload, ensure_ascii=False)

    _wipe_config()
    assert not Team.objects.exists()

    parsed = parse_config_payload(text)
    report = apply_config_import(parsed, dry_run=False)

    assert report.blocked is False
    assert not report.row_errors
    assert not report.unresolved_refs

    team = Team.objects.get(trigger=built["team"].trigger)
    settings_obj = BotSettings.load()
    assert settings_obj.ops_alert_channel_id == "C_OPS"

    calendar = DutyCalendar.objects.get(team=team, name="Основной")
    assert calendar.calendar_id == "cal@group.calendar.google.com"
    assert calendar.is_default is True

    assert DutyMember.objects.get(team=team, slack_user_id="U_DUTY").display_name == "Дежурный"

    template = IntakeTemplate.objects.get(team=team, key="tmpl-1")
    assert template.text == "See {channel_link}"

    path = IntakePath.objects.get(team=team, name="Вопрос")
    assert path.description == "Общий вопрос"

    parent_zone = Zone.objects.get(team=team, intake_path=path, name="Метрики")
    assert parent_zone.outcome_type == ZoneOutcomeType.MIRROR
    assert parent_zone.duty_calendar_id == calendar.id
    assert parent_zone.template_id == template.id

    dept_zone = Zone.objects.get(team=team, intake_path=path, name="Метрики/Биллинг")
    assert dept_zone.parent_id == parent_zone.id
    assert dept_zone.duty_role == "billing-lead"

    stub_zone = Zone.objects.get(team=team, intake_path=path, name="Аналитика")
    assert stub_zone.outcome_type == ZoneOutcomeType.STUB_LINK
    assert stub_zone.target_channel_id == "analytics-public"


def test_round_trip_dry_run_does_not_write_anything():
    _build_full_config()
    payload = build_export_payload()
    text = json.dumps(payload, ensure_ascii=False)
    _wipe_config()

    parsed = parse_config_payload(text)
    report = apply_config_import(parsed, dry_run=True)

    assert report.dry_run is True
    assert report.blocked is False
    assert not Team.objects.exists()
    assert not Zone.objects.exists()


def test_reimport_same_file_creates_no_duplicates():
    _build_full_config()
    payload = build_export_payload()
    text = json.dumps(payload, ensure_ascii=False)
    parsed = parse_config_payload(text)

    report1 = apply_config_import(parsed, dry_run=False)
    assert report1.blocked is False
    counts_after_first = {
        "team": Team.objects.count(),
        "zone": Zone.objects.count(),
        "intake_path": IntakePath.objects.count(),
        "duty_calendar": DutyCalendar.objects.count(),
        "duty_member": DutyMember.objects.count(),
        "intake_template": IntakeTemplate.objects.count(),
    }

    report2 = apply_config_import(parsed, dry_run=False)
    assert report2.blocked is False
    assert sum(report2.created.values()) == 0

    for model_name, count in counts_after_first.items():
        assert count == {
            "team": Team.objects.count(),
            "zone": Zone.objects.count(),
            "intake_path": IntakePath.objects.count(),
            "duty_calendar": DutyCalendar.objects.count(),
            "duty_member": DutyMember.objects.count(),
            "intake_template": IntakeTemplate.objects.count(),
        }[model_name], model_name


def test_reimport_updates_changed_field_without_duplicating():
    _build_full_config()
    payload = build_export_payload()
    payload["models"]["intake_template"][0]["text"] = "Updated text {channel_link}"

    report = apply_config_import(payload, dry_run=False)

    assert report.blocked is False
    assert IntakeTemplate.objects.count() == 1
    assert IntakeTemplate.objects.first().text == "Updated text {channel_link}"


def test_unresolved_team_ref_blocks_entire_import():
    payload = {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "exported_at": "2026-01-01T00:00:00+00:00",
        "models": {
            "team": [],
            "bot_settings": [],
            "duty_calendar": [
                {"team": "ghost", "name": "Cal", "calendar_id": "c@x", "is_default": False, "is_active": True}
            ],
            "duty_member": [],
            "intake_template": [],
            "intake_path": [],
            "zone": [],
        },
    }

    report = apply_config_import(payload, dry_run=False)

    assert report.blocked is True
    assert len(report.unresolved_refs) == 1
    assert not DutyCalendar.objects.exists()


def test_unresolved_ref_in_dry_run_reports_but_does_not_error():
    payload = {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "exported_at": "2026-01-01T00:00:00+00:00",
        "models": {
            "team": [],
            "bot_settings": [],
            "duty_calendar": [
                {"team": "ghost", "name": "Cal", "calendar_id": "c@x", "is_default": False, "is_active": True}
            ],
            "duty_member": [],
            "intake_template": [],
            "intake_path": [],
            "zone": [],
        },
    }

    report = apply_config_import(payload, dry_run=True)

    assert report.dry_run is True
    assert len(report.unresolved_refs) == 1
    assert not DutyCalendar.objects.exists()


def test_partial_import_referencing_preexisting_team_resolves_against_db():
    """A ref can point at a team that ALREADY exists in the DB, not only at
    a team from this same file — the resolver falls back to the DB (see
    `_find_team`)."""
    team = _team("existing")
    payload = {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "exported_at": "2026-01-01T00:00:00+00:00",
        "models": {
            "team": [],
            "bot_settings": [],
            "duty_calendar": [
                {
                    "team": team.trigger,
                    "name": "Cal",
                    "calendar_id": "c@x",
                    "is_default": False,
                    "is_active": True,
                }
            ],
            "duty_member": [],
            "intake_template": [],
            "intake_path": [],
            "zone": [],
        },
    }

    report = apply_config_import(payload, dry_run=False)

    assert report.blocked is False
    assert DutyCalendar.objects.filter(team=team, name="Cal").exists()


def test_parse_config_payload_rejects_invalid_json():
    with pytest.raises(ConfigImportFormatError):
        parse_config_payload("{not json")


def test_parse_config_payload_rejects_missing_keys():
    with pytest.raises(ConfigImportFormatError):
        parse_config_payload(json.dumps({"foo": "bar"}))


def test_parse_config_payload_rejects_mismatched_schema_version():
    payload = {"schema_version": CURRENT_SCHEMA_VERSION + 1, "models": {}}
    with pytest.raises(ConfigSchemaVersionError) as excinfo:
        parse_config_payload(json.dumps(payload))
    assert str(CURRENT_SCHEMA_VERSION) in str(excinfo.value)


def test_parse_config_payload_accepts_matching_schema_version():
    payload = {"schema_version": CURRENT_SCHEMA_VERSION, "models": {}}
    parsed = parse_config_payload(json.dumps(payload))
    assert parsed["schema_version"] == CURRENT_SCHEMA_VERSION


def test_config_export_view_requires_login():
    c = Client()
    resp = c.post(reverse("admin:config_export"))
    assert resp.status_code in (302, 403)


def test_config_export_view_requires_superuser():
    lead = User.objects.create_user("lead", password="x", is_staff=True)
    c = Client()
    c.force_login(lead)
    resp = c.post(reverse("admin:config_export"))
    assert resp.status_code == 403


def test_config_export_view_rejects_get():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:config_export"))
    assert resp.status_code == 405


def test_config_export_view_returns_json_attachment():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    _build_full_config()
    c = Client()
    c.force_login(su)

    resp = c.post(reverse("admin:config_export"))

    assert resp.status_code == 200
    assert resp["Content-Type"].startswith("application/json")
    assert "attachment" in resp["Content-Disposition"]
    body = json.loads(resp.content.decode("utf-8"))
    assert body["schema_version"] == CURRENT_SCHEMA_VERSION


def test_config_import_view_requires_superuser():
    lead = User.objects.create_user("lead", password="x", is_staff=True)
    c = Client()
    c.force_login(lead)
    resp = c.get(reverse("admin:config_import"))
    assert resp.status_code == 403


def test_config_import_view_get_200_for_superuser():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:config_import"))
    assert resp.status_code == 200


def test_config_import_view_preview_does_not_write():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    _build_full_config()
    payload_text = json.dumps(build_export_payload(), ensure_ascii=False)
    _wipe_config()
    c = Client()
    c.force_login(su)

    resp = c.post(
        reverse("admin:config_import"),
        {"stage": "preview", "raw_text": payload_text},
    )

    assert resp.status_code == 200
    assert not Team.objects.exists()
    body = resp.content.decode("utf-8")
    assert "qa" in body


def test_config_import_view_apply_creates_objects():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    _build_full_config()
    payload_text = json.dumps(build_export_payload(), ensure_ascii=False)
    _wipe_config()
    c = Client()
    c.force_login(su)

    resp = c.post(
        reverse("admin:config_import"),
        {"stage": "apply", "raw_text": payload_text},
    )

    assert resp.status_code == 200
    assert Team.objects.filter(trigger="qa").exists()


def test_config_import_view_binary_upload_shows_understandable_error():
    """A non-UTF8 file (binary) used to crash with an unhandled
    `UnicodeDecodeError` → 500. Now it's a clear form error, the page
    returns 200 and nothing gets written to the DB."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    binary_file = SimpleUploadedFile(
        "config.json", bytes(range(0x80, 0x90)), content_type="application/octet-stream"
    )

    resp = c.post(
        reverse("admin:config_import"),
        {"stage": "preview", "config_file": binary_file},
    )

    assert resp.status_code == 200
    assert "UTF-8" in resp.content.decode("utf-8")
    assert not Team.objects.exists()


def test_config_import_view_bad_schema_version_shows_error_without_writing():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    bad_text = json.dumps({"schema_version": CURRENT_SCHEMA_VERSION + 1, "models": {}})

    resp = c.post(
        reverse("admin:config_import"),
        {"stage": "preview", "raw_text": bad_text},
    )

    assert resp.status_code == 200
    assert not Team.objects.exists()


def test_resolution_mode_round_trip_preserves_older_backups_and_rejects_strings():
    team = _team(resolution_workflow=True)
    payload = build_export_payload()
    row = payload["models"]["team"][0]
    assert row["resolution_workflow"] is True
    del row["resolution_workflow"]
    assert not apply_config_import(payload, dry_run=False).blocked
    team.refresh_from_db()
    assert team.resolution_workflow
    row["resolution_workflow"] = "false"
    assert apply_config_import(payload, dry_run=False).blocked
    team.refresh_from_db()
    assert team.resolution_workflow
    row["resolution_workflow"] = False
    assert not apply_config_import(payload, dry_run=False).blocked
    team.refresh_from_db()
    assert not team.resolution_workflow
