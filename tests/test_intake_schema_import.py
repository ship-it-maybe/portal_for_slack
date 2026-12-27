"""Import the intake tree schema from a CSV/pasted table.

Three levels:
- the parser (`parse_rows`) — forgives merged cells, auto-detects the
  delimiter, flexibly matches headers (including non-technical-user
  phrasing);
- the heuristic (`guess_outcome_type`) — free text → technical slug,
  including a run against a variety of everyday phrasings ("show
  recognition row by row");
- `apply_import` — an upsert transaction, dry-run, blocks on unrecognized
  rows, reports "already in the DB, not in the file";
- the admin view (`intake_schema_import_view`) — a two-step POST-only flow
  (preview → apply), team-scoped, entry points from the tree/homepage.
"""

from __future__ import annotations

import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from core.models import IntakePath, IntakeTemplate, Team, TeamMembership, Zone, ZoneOutcomeType
from core.services.intake_import import (
    IntakeImportFormatError,
    apply_import,
    guess_outcome_type,
    parse_rows,
)

pytestmark = pytest.mark.django_db


def _team(trigger="qa", **kw):
    return Team.objects.create(
        trigger=trigger, internal_channel_id=f"C_INT_{trigger}", created_by="t", **kw
    )


HEADER = "path_name,path_description,zone_name,outcome_type,role_or_channel,template_text"


def test_guess_outcome_type_empty_defaults_to_mirror():
    assert guess_outcome_type("") == ZoneOutcomeType.MIRROR
    assert guess_outcome_type("   ") == ZoneOutcomeType.MIRROR


def test_guess_outcome_type_exact_slug_passthrough():
    assert guess_outcome_type("stub_link") == ZoneOutcomeType.STUB_LINK
    assert guess_outcome_type("DUTY_PING") == ZoneOutcomeType.DUTY_PING


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Пиши в duty", ZoneOutcomeType.DUTY_PING),
        ("Пиши в SOS", ZoneOutcomeType.DUTY_PING),
        ("Создаем тред в HR support", ZoneOutcomeType.MIRROR),
        ("иди в канал IT-access", ZoneOutcomeType.STUB_LINK),
        ("Пиши в канал (HR документы)", ZoneOutcomeType.STUB_LINK),
        ("саджест — ссылку на базу знаний", ZoneOutcomeType.SUGGEST),
        ("подборка ссылок", ZoneOutcomeType.SUGGEST),
    ],
)
def test_guess_outcome_type_recognizes_everyday_phrasing(raw, expected):
    assert guess_outcome_type(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "Флоу ВИП",
        "Пиши в паркинг",
        "Другой вопрос",
    ],
)
def test_guess_outcome_type_unrecognized_returns_none(raw):
    """A row with no recognizable keyword explicitly requires a manual
    choice rather than a random guess (the risk of a wrong mapping
    outweighs an extra click)."""
    assert guess_outcome_type(raw) is None


def test_parse_rows_forgives_merged_cell_continuation():
    text = (
        f"{HEADER}\n"
        "Вопрос,Общий подзаголовок,Домен раз,mirror,,\n"
        ",,Домен два,duty_ping,sos,\n"
    )
    rows = parse_rows(text)
    assert len(rows) == 2
    assert rows[0].path_name == "Вопрос"
    assert rows[1].path_name == "Вопрос"  # inherited from the group
    assert rows[1].path_description == "Общий подзаголовок"


def test_parse_rows_description_reset_on_new_group_even_if_blank():
    text = (
        f"{HEADER}\n"
        "A,Описание A,Домен 1,,,\n"
        "B,,Домен 2,,,\n"  # new group, blank description — does NOT inherit the previous group's description
    )
    rows = parse_rows(text)
    assert rows[1].path_name == "B"
    assert rows[1].path_description == ""


def test_parse_rows_skips_fully_blank_rows():
    text = f"{HEADER}\nA,,Домен,,,\n,,,,,\nB,,Домен2,,,\n"
    rows = parse_rows(text)
    assert len(rows) == 2
    assert [r.zone_name for r in rows] == ["Домен", "Домен2"]


def test_parse_rows_missing_zone_name_column_raises_format_error():
    with pytest.raises(IntakeImportFormatError):
        parse_rows("path_name,outcome_type\nA,mirror\n")


def test_parse_rows_empty_text_returns_empty_list():
    assert parse_rows("") == []
    assert parse_rows("   \n  ") == []


def test_parse_rows_detects_tab_delimiter():
    text = f"{HEADER}\nA\tОписание\tДомен\tmirror\t\t\n".replace(",", "\t")
    rows = parse_rows(text)
    assert len(rows) == 1
    assert rows[0].zone_name == "Домен"


def test_parse_rows_detects_semicolon_delimiter():
    text = HEADER.replace(",", ";") + "\nA;Описание;Домен;mirror;;\n"
    rows = parse_rows(text)
    assert len(rows) == 1
    assert rows[0].zone_name == "Домен"


def test_parse_rows_matches_real_world_literal_headers():
    """Flexible header matching: non-technical-user phrasing (full
    sentence headers) is recognized just as well as technical column
    names — more resilient to column reordering."""
    text = (
        "Куда обращаемся?,О чем,Развилка - какая тема вопроса?,"
        "Что делаем с обращением,Кто отвечает,"
        "Что пишем в ответе\n"
        "IT support,Доступы и оборудование,Доступы,"
        "иди в канал IT-support,ссылка на канал,\n"
    )
    rows = parse_rows(text)
    assert len(rows) == 1
    row = rows[0]
    assert row.path_name == "IT support"
    assert row.zone_name == "Доступы"
    assert row.guessed_outcome_type == ZoneOutcomeType.STUB_LINK


def test_parse_rows_zone_name_blank_row_keeps_path_only():
    """A row with `path_name` filled in but `zone_name` blank is a
    legitimate case (a catch-all "Other" entry at the end of a file) —
    a path with no domains."""
    text = f"{HEADER}\nОпределяем позже,,,,,\n"
    rows = parse_rows(text)
    assert len(rows) == 1
    assert rows[0].path_name == "Определяем позже"
    assert rows[0].zone_name == ""


def _row(text: str):
    return parse_rows(f"{HEADER}\n{text}")[0]


def test_apply_dry_run_does_not_persist():
    team = _team()
    row = _row("Вопрос,,Метрики,mirror,,")

    report = apply_import(team, [row], dry_run=True)

    assert report.dry_run is True
    assert report.created_paths == 1
    assert report.created_zones == 1
    assert not IntakePath.objects.filter(team=team).exists()
    assert not Zone.objects.filter(team=team).exists()


def test_apply_creates_path_and_zone():
    team = _team()
    row = _row("Вопрос,Подзаголовок,Метрики,mirror,,")

    report = apply_import(team, [row], dry_run=False)

    assert report.created_paths == 1
    assert report.created_zones == 1
    path = IntakePath.objects.get(team=team, name="Вопрос")
    assert path.description == "Подзаголовок"
    zone = Zone.objects.get(team=team, name="Метрики")
    assert zone.intake_path_id == path.id
    assert zone.outcome_type == ZoneOutcomeType.MIRROR


def test_apply_is_idempotent_no_duplicates_on_reimport():
    team = _team()
    rows = [_row("Вопрос,,Метрики,mirror,,")]

    apply_import(team, rows, dry_run=False)
    rows2 = [_row("Вопрос,,Метрики,mirror,,")]
    report2 = apply_import(team, rows2, dry_run=False)

    assert report2.created_paths == 0
    assert report2.updated_paths == 1
    assert report2.created_zones == 0
    assert report2.updated_zones == 1
    assert IntakePath.objects.filter(team=team, name="Вопрос").count() == 1
    assert Zone.objects.filter(team=team, name="Метрики").count() == 1


def test_apply_updates_existing_zone_outcome_on_reimport():
    team = _team()
    apply_import(team, [_row("Вопрос,,Метрики,mirror,,")], dry_run=False)

    row2 = _row("Вопрос,,Метрики,duty_ping,sos,")
    report2 = apply_import(team, [row2], dry_run=False)

    assert report2.updated_zones == 1
    zone = Zone.objects.get(team=team, name="Метрики")
    assert zone.outcome_type == ZoneOutcomeType.DUTY_PING
    assert zone.duty_role == "sos"


def test_apply_allows_same_zone_name_in_different_paths_and_reimports_by_path_key():
    team = _team()
    rows = [
        _row("Вопрос,,Операционное управление,mirror,,"),
        _row("Инцидент,,Операционное управление,suggest,,Смотри {channel_link}"),
    ]

    report = apply_import(team, rows, dry_run=False)

    assert report.created_zones == 2
    assert (
        Zone.objects.filter(team=team, name="Операционное управление").count() == 2
    )

    incident_row = _row("Инцидент,,Операционное управление,duty_ping,lead,")
    report2 = apply_import(team, [incident_row], dry_run=False)

    assert report2.updated_zones == 1
    question_path = IntakePath.objects.get(team=team, name="Вопрос")
    incident_path = IntakePath.objects.get(team=team, name="Инцидент")
    question_zone = Zone.objects.get(
        team=team, intake_path=question_path, name="Операционное управление"
    )
    incident_zone = Zone.objects.get(
        team=team, intake_path=incident_path, name="Операционное управление"
    )
    assert question_zone.outcome_type == ZoneOutcomeType.MIRROR
    assert incident_zone.outcome_type == ZoneOutcomeType.DUTY_PING
    assert incident_zone.duty_role == "lead"


def test_apply_creates_template_from_text_and_links_zone():
    team = _team()
    row = _row("Вопрос,,Подборка,suggest,,Смотри {channel_link}")

    apply_import(team, [row], dry_run=False)

    zone = Zone.objects.get(team=team, name="Подборка")
    assert zone.template is not None
    assert zone.template.text == "Смотри {channel_link}"
    # The zone name here is pure Cyrillic, so slugify(allow_unicode=False)
    # gives an empty string → fallback "outcome" (same principle as
    # `_unique_template_key` in the tree builder, core/dashboards.py).
    assert zone.template.key == "outcome"


def test_apply_updates_existing_template_text_on_reimport():
    team = _team()
    apply_import(
        team, [_row("Вопрос,,Подборка,suggest,,Старый текст {channel_link}")], dry_run=False
    )
    tmpl_key = Zone.objects.get(team=team, name="Подборка").template.key

    row2 = _row("Вопрос,,Подборка,suggest,,Новый текст {channel_link}")
    report2 = apply_import(team, [row2], dry_run=False)

    assert report2.updated_templates == 1
    assert report2.created_templates == 0
    tmpl = IntakeTemplate.objects.get(team=team, key=tmpl_key)
    assert tmpl.text == "Новый текст {channel_link}"
    assert IntakeTemplate.objects.filter(team=team).count() == 1


def test_apply_duty_ping_missing_role_is_row_error_not_crash():
    team = _team()
    row = _row("Вопрос,,Домен,duty_ping,,")  # no role_or_channel

    report = apply_import(team, [row], dry_run=False)

    assert report.created_zones == 0
    assert len(report.row_errors) == 1
    assert not Zone.objects.filter(team=team, name="Домен").exists()


def test_apply_stub_link_without_channel_or_placeholder_is_row_error():
    team = _team()
    row = _row("Вопрос,,Домен,stub_link,,")  # no channel and no {channel_link} in the text

    report = apply_import(team, [row], dry_run=False)

    assert len(report.row_errors) == 1
    assert not Zone.objects.filter(team=team, name="Домен").exists()


def test_apply_partial_batch_one_bad_row_others_still_applied():
    """One invalid row doesn't sink the rest — same principle as the
    row-level isolation in the roster import."""
    team = _team()
    rows = parse_rows(
        f"{HEADER}\n"
        "Вопрос,,Хорошая,mirror,,\n"
        "Вопрос,,Плохая,duty_ping,,\n"
    )

    report = apply_import(team, rows, dry_run=False)

    assert report.created_zones == 1
    assert len(report.row_errors) == 1
    assert Zone.objects.filter(team=team, name="Хорошая").exists()
    assert not Zone.objects.filter(team=team, name="Плохая").exists()


def test_apply_blocks_entire_import_when_unresolved_row_and_not_dry_run():
    team = _team()
    rows = parse_rows(
        f"{HEADER}\n"
        "Вопрос,,Хорошая,mirror,,\n"
        "Вопрос,,Непонятная,Флоу ВИП,,\n"  # unrecognized outcome
    )
    assert rows[1].outcome_type is None

    report = apply_import(team, rows, dry_run=False)

    assert report.blocked is True
    assert report.unresolved_lines == [rows[1].line]
    # NOTHING got applied — not even the valid row.
    assert not Zone.objects.filter(team=team).exists()
    assert not IntakePath.objects.filter(team=team).exists()


def test_apply_dry_run_computes_resolved_counts_despite_unresolved_rows():
    team = _team()
    rows = parse_rows(
        f"{HEADER}\n"
        "Вопрос,,Хорошая,mirror,,\n"
        "Вопрос,,Непонятная,Флоу ВИП,,\n"
    )

    report = apply_import(team, rows, dry_run=True)

    assert report.blocked is False
    assert report.unresolved_lines == [rows[1].line]
    assert report.created_zones == 1  # the valid row counted, the unresolved one didn't
    assert not Zone.objects.filter(team=team).exists()  # dry-run writes nothing


def test_apply_manual_override_resolves_previously_unresolved_row():
    team = _team()
    rows = parse_rows(f"{HEADER}\nВопрос,,Непонятная,Флоу ВИП,,\n")
    assert rows[0].outcome_type is None
    rows[0].outcome_type = ZoneOutcomeType.STUB_LINK  # operator fixed it via the select
    rows[0].role_or_channel = "vip-channel"

    report = apply_import(team, rows, dry_run=False)

    assert report.blocked is False
    assert report.created_zones == 1
    zone = Zone.objects.get(team=team, name="Непонятная")
    assert zone.outcome_type == ZoneOutcomeType.STUB_LINK
    assert zone.target_channel_id == "vip-channel"


def test_apply_reports_existing_zone_missing_from_file_without_deleting():
    team = _team()
    path = IntakePath.objects.create(team=team, name="Старый тип")
    Zone.objects.create(team=team, name="Забытый домен", intake_path=path, is_active=True)
    row = _row("Вопрос,,Новый домен,mirror,,")

    report = apply_import(team, [row], dry_run=False)

    assert any("Забытый домен" in name for name in report.missing_zone_names)
    # not deleted:
    assert Zone.objects.filter(team=team, name="Забытый домен").exists()


def test_apply_path_only_row_creates_path_without_zone():
    team = _team()
    row = _row("Определяем позже,,,,,")
    assert row.zone_name == ""

    report = apply_import(team, [row], dry_run=False)

    assert report.created_paths == 1
    assert report.created_zones == 0
    assert IntakePath.objects.filter(team=team, name="Определяем позже").exists()


def test_apply_duty_role_slugified_from_free_text():
    """The real "who to mention" column is free text, not a ready-made
    slug; `duty_role` is a `SlugField`, so the import itself normalizes the
    value into a valid slug."""
    team = _team()
    row = _row("Вопрос,,Домен,duty_ping,sos дежурный - меншн,")

    apply_import(team, [row], dry_run=False)

    zone = Zone.objects.get(team=team, name="Домен")
    assert zone.duty_role  # non-empty
    assert " " not in zone.duty_role


def test_apply_scoped_by_team_same_zone_name_different_teams():
    team_a, team_b = _team("a"), _team("b")
    row_a = _row("Вопрос,,Домен,mirror,,")
    row_b = _row("Вопрос,,Домен,mirror,,")

    apply_import(team_a, [row_a], dry_run=False)
    apply_import(team_b, [row_b], dry_run=False)

    assert Zone.objects.filter(team=team_a, name="Домен").exists()
    assert Zone.objects.filter(team=team_b, name="Домен").exists()


@pytest.mark.parametrize(
    "raw,recognized",
    [
        ("иди в канал IT-support", True),
        ("", True),  # empty → defaults to mirror
        ("Пиши в duty", True),
        ("Пиши в SOS", True),
        ("Пиши в канал (HR поддержка)", True),
        ("Отпуск оформляем сам", False),
        ("Пиши в бухгалтерию", False),
        ("Создаем тред в HR support", True),
        # Two department names unfamiliar to the heuristic → not recognized.
        ("Ставь задачу в БУХГАЛТЕРИЮ\nСтавь задачу в АДМИНИСТРАЦИЮ", False),
    ],
)
def test_guess_outcome_type_against_everyday_phrasing(raw, recognized):
    guess = guess_outcome_type(raw)
    assert (guess is not None) == recognized


def test_intake_schema_import_view_requires_login():
    c = Client()
    resp = c.get(reverse("admin:intake_schema_import"))
    assert resp.status_code in (302, 403)


def test_intake_schema_import_view_get_200():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_schema_import"))
    assert resp.status_code == 200


def test_intake_schema_import_view_preview_shows_recognized_rows():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    c = Client()
    c.force_login(su)

    resp = c.post(
        reverse("admin:intake_schema_import"),
        {
            "stage": "preview",
            "team": team.id,
            "pasted_text": f"{HEADER}\nВопрос,,Метрики,mirror,,",
        },
    )
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Метрики" in body
    assert not Zone.objects.filter(team=team).exists()  # preview writes nothing


def test_intake_schema_import_view_preview_flags_unresolved_row():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    c = Client()
    c.force_login(su)

    resp = c.post(
        reverse("admin:intake_schema_import"),
        {
            "stage": "preview",
            "team": team.id,
            "pasted_text": f"{HEADER}\nВопрос,,Непонятная,Флоу ВИП,,",
        },
    )
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "Непонятная" in body
    # `.isi-row--unresolved` was replaced by the shared table modifier
    # `.scb-report-table__row--flag` (scb-theme.css).
    assert "scb-report-table__row--flag" in body


def test_intake_schema_import_view_apply_creates_objects_and_shows_report():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    c = Client()
    c.force_login(su)
    raw_text = f"{HEADER}\nВопрос,,Метрики,mirror,,"

    resp = c.post(
        reverse("admin:intake_schema_import"),
        {"stage": "apply", "team": team.id, "raw_text": raw_text},
    )

    assert resp.status_code == 200
    assert Zone.objects.filter(team=team, name="Метрики").exists()
    body = resp.content.decode("utf-8")
    assert "Импорт завершён" in body


def test_intake_schema_import_view_apply_blocked_without_override():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    c = Client()
    c.force_login(su)
    raw_text = f"{HEADER}\nВопрос,,Непонятная,Флоу ВИП,,"

    resp = c.post(
        reverse("admin:intake_schema_import"),
        {"stage": "apply", "team": team.id, "raw_text": raw_text},
    )

    assert resp.status_code == 200
    assert not Zone.objects.filter(team=team).exists()


def test_intake_schema_import_view_apply_succeeds_after_manual_override():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    c = Client()
    c.force_login(su)
    # role_or_channel is filled in ("vip-channel") — needed for the
    # stub_link override to pass `outcome_problems()` validation (requires
    # either a channel or {channel_link} in the template).
    raw_text = f"{HEADER}\nВопрос,,Непонятная,Флоу ВИП,vip-channel,"
    rows = parse_rows(raw_text)
    line = rows[0].line

    resp = c.post(
        reverse("admin:intake_schema_import"),
        {
            "stage": "apply",
            "team": team.id,
            "raw_text": raw_text,
            f"outcome_{line}": ZoneOutcomeType.STUB_LINK,
        },
    )

    assert resp.status_code == 200
    assert Zone.objects.filter(team=team, name="Непонятная").exists()


def test_intake_schema_import_view_uploaded_csv_file():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    c = Client()
    c.force_login(su)
    csv_file = SimpleUploadedFile(
        "schema.csv",
        f"{HEADER}\nВопрос,,Метрики,mirror,,".encode(),
        content_type="text/csv",
    )

    resp = c.post(
        reverse("admin:intake_schema_import"),
        {"stage": "preview", "team": team.id, "csv_file": csv_file, "pasted_text": ""},
    )

    assert resp.status_code == 200
    assert "Метрики" in resp.content.decode("utf-8")


def test_intake_schema_import_view_binary_upload_shows_understandable_error():
    """A non-UTF8 file (binary) used to crash with an unhandled
    `UnicodeDecodeError` → 500. Now it's a clear form error (`format_error`),
    same as other import problems, and the page returns 200."""
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    c = Client()
    c.force_login(su)
    binary_file = SimpleUploadedFile(
        "schema.csv", bytes(range(0x80, 0x90)), content_type="application/octet-stream"
    )

    resp = c.post(
        reverse("admin:intake_schema_import"),
        {"stage": "preview", "team": team.id, "csv_file": binary_file, "pasted_text": ""},
    )

    assert resp.status_code == 200
    assert "UTF-8" in resp.content.decode("utf-8")
    assert not Zone.objects.filter(team=team).exists()


def test_intake_schema_import_view_team_field_scoped_for_lead():
    lead = User.objects.create_user("lead", password="x", is_staff=True)
    from django.contrib.auth.models import Permission

    lead.user_permissions.set(Permission.objects.all())
    own_team, foreign_team = _team("own"), _team("foreign")
    TeamMembership.objects.create(user=lead, team=own_team)

    c = Client()
    c.force_login(lead)
    resp = c.get(reverse("admin:intake_schema_import"))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert f'value="{own_team.id}"' in body
    assert f'value="{foreign_team.id}"' not in body


def test_intake_schema_import_example_view_returns_csv():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    c = Client()
    c.force_login(su)
    resp = c.get(reverse("admin:intake_schema_import_example"))
    assert resp.status_code == 200
    assert resp["Content-Type"].startswith("text/csv")
    assert b"zone_name" in resp.content


def test_intake_tree_empty_state_links_to_import():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    c = Client()
    c.force_login(su)

    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert reverse("admin:intake_schema_import") in body
    assert "coming soon" not in body.lower()


def test_intake_tree_shows_persistent_import_link_when_not_empty():
    su = User.objects.create_superuser("su", "su@example.org", "x")
    team = _team()
    IntakePath.objects.create(team=team, name="Вопрос")
    c = Client()
    c.force_login(su)

    resp = c.get(reverse("admin:intake_tree"), {"team": team.id})
    assert resp.status_code == 200
    assert reverse("admin:intake_schema_import") in resp.content.decode("utf-8")


def test_import_view_keeps_distinct_replies_and_duty_role_after_reimport():
    team = _team()
    c = Client()
    c.force_login(User.objects.create_superuser("su", "su@example.org", "x"))
    url = reverse("admin:intake_schema_import")
    raw = (
        f"{HEADER}\n"
        "Доступ,,Зарплата,suggest,,Напишите в расчётный отдел.\n"
        "Доступ,,Отпуск,suggest,,Откройте график отпусков.\n"
        "Доступ,,Статья,mirror,docs,\n"
    )
    assert c.post(url, {"team": team.id, "stage": "preview", "pasted_text": raw}).status_code == 200
    assert not Zone.objects.filter(team=team).exists()
    assert not IntakeTemplate.objects.filter(team=team).exists()
    for text in (raw, raw.replace("расчётный", "кадровый").replace(",docs,", ",,")):
        resp = c.post(url, {"team": team.id, "stage": "apply", "raw_text": text})
        assert resp.status_code == 200
        assert "Импорт завершён" in resp.content.decode()
        zones = {z.name: z for z in Zone.objects.filter(team=team).select_related("template")}
        assert zones["Зарплата"].template.text == text.splitlines()[1].split(",")[-1]
        assert zones["Отпуск"].template.text == "Откройте график отпусков."
        assert zones["Статья"].duty_role == "docs"
        assert IntakeTemplate.objects.filter(team=team).count() == 2


def test_reimport_keeps_templates_separate_across_paths_and_leaves_unused_keys_alone():
    team = _team()
    unused = IntakeTemplate.objects.create(team=team, key="outcome", text="Заготовка")
    rows = [_row("Вопрос,,Статья,suggest,,Ответ"), _row("Инцидент,,Статья,suggest,,Эскалация")]
    report = apply_import(team, rows, dry_run=False)
    assert report.created_templates == 2
    assert not report.row_errors
    report = apply_import(team, rows[::-1], dry_run=False)
    assert report.created_templates == 0
    unused.refresh_from_db()
    assert unused.text == "Заготовка"
    assert dict(Zone.objects.filter(team=team).values_list("intake_path__name", "template__text")) == {
        "Вопрос": "Ответ",
        "Инцидент": "Эскалация",
    }


@pytest.mark.parametrize("other", ["zone", "path"])
def test_import_updates_only_one_branch_of_an_existing_shared_template(other):
    team = _team()
    apply_import(team, [_row("Вопрос,,Статья,suggest,,Общий")], dry_run=False)
    shared = IntakeTemplate.objects.get(team=team)
    if other == "zone":
        Zone.objects.create(team=team, name="Другая", outcome_type="suggest", template=shared)
    else:
        IntakePath.objects.create(team=team, name="Другой", outcome_type="suggest", template=shared)
    report = apply_import(team, [_row("Вопрос,,Статья,suggest,,Своя версия")], dry_run=False)
    shared.refresh_from_db()
    assert not report.row_errors
    assert shared.text == "Общий"
    assert Zone.objects.get(team=team, name="Статья").template.text == "Своя версия"
    assert report.created_templates == 1


def test_invalid_zone_cannot_edit_or_create_a_template():
    team = _team()
    apply_import(team, [_row("Вопрос,,Статья,suggest,,Сохранить")], dry_run=False)
    report = apply_import(
        team,
        [
            _row("Вопрос,,Статья,duty_ping,,Не заменять"),
            _row("Вопрос,,Новая,duty_ping,,Не создавать"),
            _row("Вопрос,,Рабочая,mirror,docs,"),
        ],
        dry_run=False,
    )
    assert len(report.row_errors) == 2
    assert report.created_zones == 1
    assert report.updated_templates == report.created_templates == 0
    assert IntakeTemplate.objects.get(team=team).text == "Сохранить"
    assert Zone.objects.get(team=team, name="Статья").outcome_type == "suggest"


def test_invalid_parent_does_not_create_a_standalone_zone_or_change_an_existing_one():
    team = _team()
    existing = Zone.objects.create(team=team, name="Домен", outcome_type="mirror", duty_role="lead")
    long_name = "x" * 25
    report = apply_import(
        team,
        [_row(f"{long_name},,Домен,suggest,,Не менять"), _row(f"{long_name},,Другая,mirror,,")],
        dry_run=False,
    )
    assert report.row_errors
    assert report.created_zones == report.updated_zones == 0
    assert not IntakeTemplate.objects.filter(team=team).exists()
    existing.refresh_from_db()
    assert existing.duty_role == "lead"
    assert existing.outcome_type == "mirror"


def test_invalid_role_does_not_change_mirrored_route():
    team = _team()
    path = IntakePath.objects.create(team=team, name="Вопрос")
    zone = Zone.objects.create(
        team=team, intake_path=path, name="Статья", outcome_type="mirror", duty_role="lead"
    )
    report = apply_import(team, [_row("Вопрос,,Статья,mirror,название роли,")], dry_run=False)
    assert report.row_errors
    zone.refresh_from_db()
    assert zone.duty_role == "lead"


def test_long_similar_topic_names_get_distinct_valid_template_keys():
    team = _team()
    stem = "p" * 70
    rows = [_row(f"Доступ,,{stem}{i},suggest,,Ответ {i}") for i in (1, 2)]
    report = apply_import(team, rows, dry_run=False)
    assert not report.row_errors
    assert report.created_templates == 2
    assert all(len(t.key) <= 64 for t in IntakeTemplate.objects.filter(team=team))


@pytest.mark.parametrize("action,value", [
    ("stub_link", "https://slack.com/C123"),
    ("stub_link", "wrong channel"),
    ("stub_link", "C" + "A" * 32),
    ("duty_ping", "a" * 33),
])
def test_import_rejects_bad_destinations_without_truncating_or_overwriting(action, value):
    team = _team()
    apply_import(team, [_row("Вопрос,,Help,stub_link,CVALID,Original {channel_link}")], dry_run=False)
    zone = Zone.objects.get(team=team, name="Help")
    for dry_run in (True, False):
        report = apply_import(team, [_row(f"Вопрос,,Help,{action},{value},Changed")], dry_run=dry_run)
        assert len(report.row_errors) == 1
        zone.refresh_from_db()
        assert zone.target_channel_id == "CVALID" and zone.template.text == "Original {channel_link}"


@pytest.mark.parametrize("target", ["C01234567", "#help-desk", "hr_support", "<#C123|help>"])
def test_legacy_channel_reference_still_validates_but_url_does_not(target):
    from django.core.exceptions import ValidationError
    from core.services.intake import outcome_problems

    team = _team()
    path = IntakePath(team=team, name="Help", outcome_type=ZoneOutcomeType.STUB_LINK, target_channel_id=target)
    path.full_clean()
    assert not outcome_problems(path)
    path.target_channel_id = "https://example.org/doc"
    assert outcome_problems(path)
    with pytest.raises(ValidationError):
        path.full_clean()
    path.is_active = False
    path.full_clean()


def test_import_can_turn_a_channel_link_into_a_saved_reply():
    team = _team()
    apply_import(team, [_row("Вопрос,,Help,stub_link,C123,See {channel_link}")], dry_run=False)
    result = apply_import(team, [_row("Вопрос,,Help,suggest,,See the docs")], dry_run=False)
    assert not result.row_errors
    zone = Zone.objects.get(team=team, name="Help")
    assert zone.outcome_type == ZoneOutcomeType.SUGGEST
    assert zone.template.text == "See the docs"
