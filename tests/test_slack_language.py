"""Slack message language: resolve team -> global setting -> environment.

Slack does not use `LocaleMiddleware`; it activates the language only for admin
HTTP requests. Slack events and Celery tasks must explicitly activate the language
around posting, or an English deployment still writes in `LANGUAGE_CODE`.

Evidence: core/services/settings_resolver.py (`get_language`),
core/services/i18n.py (`bot_language`).
"""

import re
from unittest.mock import MagicMock

import pytest
from django.utils.translation import get_language, gettext

from core.services import settings_resolver as sr
from core.services.i18n import bot_language

pytestmark = pytest.mark.django_db

_CYRILLIC_RE = re.compile(r"[а-яёА-ЯЁ]")


def _set_global(**kw):
    from core.models import BotSettings

    bs = BotSettings.load()
    for k, v in kw.items():
        setattr(bs, k, v)
    bs.save()
    return bs


def _make_team(**kw):
    from core.models import Team

    defaults = dict(trigger="t1", internal_channel_id="C1", created_by="t")
    defaults.update(kw)
    return Team.objects.create(**defaults)


def test_env_fallback_when_nothing_configured(settings):
    from core.models import BotSettings

    settings.BOT_LANGUAGE = "en"
    BotSettings.objects.all().delete()  # post_delete → bump_version()

    assert sr.get_language() == "en"


def test_fresh_botsettings_singleton_defers_to_env_language(settings):
    from core.models import BotSettings

    settings.BOT_LANGUAGE = "en"
    BotSettings.objects.all().delete()  # post_delete → bump_version()
    bs = BotSettings.load()  # get_or_create(pk=1) uses model defaults

    assert bs.language == ""
    assert sr.get_language() == "en"


def test_fresh_migrate_leaves_botsettings_language_blank(settings):
    """A real migration must blank the language on the pre-existing singleton.

    The preceding test deletes and recreates the row, which exercises model
    defaults rather than the production migration path. On a genuinely fresh
    database, `BotSettings(pk=1)` already exists because the seed migration created
    it before the language field was added. Adding that field with `default='ru'`
    populated the existing row. Merely changing the model default later did not
    update it, so a fresh deployment with `BOT_LANGUAGE=en` still read 'ru' from
    the database.

    This test uses `MigrationExecutor`, not ORM defaults, to migrate from the state
    before the language field to the current head. The involved data migration has
    a no-op reverse function and the field migrations are reversible schema changes.

    Evidence: core/migrations/0055_botsettings_language_blank_env_fallback.py.
    """
    from django.apps import apps as real_apps
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    from core.models import BotSettings

    settings.BOT_LANGUAGE = "en"

    # Ensure the singleton exists before rollback, as it does in a real database
    # where the seed migration created it before the language field was added.
    BotSettings.load()

    executor = MigrationExecutor(connection)
    leaf_nodes = [n for n in executor.loader.graph.leaf_nodes() if n[0] == "core"]
    assert len(leaf_nodes) == 1, "Expected exactly one leaf migration in core."
    head = leaf_nodes[0]

    try:
        # Roll back to the state before the language field was added. The singleton
        # remains because the much earlier seed migration is unaffected.
        executor.migrate([("core", "0052_request_closed_notice_sent_at")])
        executor.loader.build_graph()

        # Migrate to the head to reproduce `manage.py migrate` on an empty database,
        # including the old 'ru' population of the existing row.
        executor.migrate([head])
        executor.loader.build_graph()

        real_apps.clear_cache()
        bs = BotSettings.objects.get(pk=1)
        assert bs.language == "", (
            f"Language {bs.language!r} still overrides BOT_LANGUAGE after migration 0055."
        )
    finally:
        # Always restore the migration head after an assertion failure so later
        # tests never inherit an intermediate schema state.
        executor2 = MigrationExecutor(connection)
        executor2.migrate([head])
        executor2.loader.build_graph()


def test_global_setting_overrides_env(settings):
    settings.BOT_LANGUAGE = "en"
    _set_global(language="ru")

    assert sr.get_language() == "ru"


def test_team_override_wins_over_global():
    _set_global(language="ru")
    team = _make_team(language="en")

    assert sr.get_language(team) == "en"
    assert sr.get_language(None) == "ru"


def test_empty_team_value_means_inherit():
    _set_global(language="en")
    team = _make_team(language="")

    assert sr.get_language(team) == "en"


def test_unsupported_language_falls_back_to_default(settings):
    """An invalid database value must not make the bot post raw message IDs.

    An administrator can mistype the configured language or choose one without a
    translation catalog. The bot must then use the default instead of exposing
    untranslated English message IDs to a Russian team.
    """
    settings.BOT_LANGUAGE = "ru"
    _set_global(language="klingon")

    assert sr.get_language() == "ru"


def test_bot_language_activates_translation():
    """The Russian catalog contains "Save"; translation applies only in context."""
    team = _make_team(language="ru")

    with bot_language(team):
        assert get_language() == "ru"
        assert gettext("Save") == "Сохранить"

    team_en = _make_team(trigger="t2", internal_channel_id="C2", language="en")
    with bot_language(team_en):
        assert get_language() == "en"
        assert gettext("Save") == "Save"


def test_create_prompt_follows_team_language():
    """The team setting reaches the text that an author sees in Slack."""
    from bolt.blocks import ephemeral

    team_ru = _make_team(language="ru")
    with bot_language(team_ru):
        blocks = ephemeral.build_create_prompt("helpdesk", {}, prefix="!")
    assert "Создать запрос для" in blocks[0]["text"]["text"]
    assert blocks[1]["elements"][0]["text"]["text"] == "Создать запрос"
    assert blocks[1]["elements"][1]["text"]["text"] == "Не нужно"

    team_en = _make_team(trigger="t3", internal_channel_id="C3", language="en")
    with bot_language(team_en):
        blocks = ephemeral.build_create_prompt("helpdesk", {}, prefix="!")
    assert "Create a request for" in blocks[0]["text"]["text"]
    assert blocks[1]["elements"][0]["text"]["text"] == "Create request"
    assert blocks[1]["elements"][1]["text"]["text"] == "Not needed"


def test_localized_decorator_activates_bot_language_and_restores():
    from django.utils.translation import activate

    from core.services.i18n import localized

    _set_global(language="en")
    activate("ru")
    seen = {}

    @localized
    def handler():
        seen["lang"] = get_language()

    handler()

    assert seen["lang"] == "en"
    assert get_language() == "ru"


def test_every_slack_handler_is_language_wrapped():
    """Every registered handler must be wrapped by `localized`.

    Otherwise a new handler silently uses `LANGUAGE_CODE` instead of the team's
    language, a defect that ordinary handler tests may not expose.
    """
    from bolt import listeners

    registered = []

    class _StubApp:
        def event(self, _name):
            def deco(fn):
                registered.append(fn)
                return fn

            return deco

        def action(self, _name):
            return lambda fn: registered.append(fn) or fn

        def view(self, _name):
            return lambda fn: registered.append(fn) or fn

    listeners.register(_StubApp())

    assert registered, "No handlers registered. Check the Bolt test double."
    unwrapped = [fn.__name__ for fn in registered if not getattr(fn, "_bot_localized", False)]
    assert not unwrapped, f"Handlers missing language activation {unwrapped}"


def test_bot_language_restores_previous_language():
    """Reusable worker threads must not leak one team's language into another."""
    from django.utils.translation import activate

    activate("ru")
    team_en = _make_team(language="en")

    with bot_language(team_en):
        assert get_language() == "en"

    assert get_language() == "ru"


def _collect_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _collect_strings(v)
    elif isinstance(obj, list | tuple):
        for v in obj:
            yield from _collect_strings(v)


def _assert_no_cyrillic(call_args_list, *, label):
    for c in call_args_list:
        for s in _collect_strings(list(c.args) + list(c.kwargs.values())):
            match = _CYRILLIC_RE.search(s)
            assert not match, (
                f"{label} includes Cyrillic in an English notification {s!r}"
            )


def _set_bot_settings_language(lang: str):
    from core.models import BotSettings

    bs = BotSettings.load()
    bs.language = lang
    bs.save()
    return bs


def test_team_language_reaches_create_and_answer_and_edit_flow(monkeypatch):
    """An English team setting must reach every create, answer, and edit post.

    This includes both modals, the author confirmation, the internal card, the
    source-thread reply, and the source-message deletion notice.
    """
    from bolt.constants import ANSWER_TEXT_ACTION, ANSWER_TEXT_BLOCK
    from bolt.handlers import answer, create_request, edits
    from core.models import Request, Team
    from core.services.payload import encode_payload

    _set_bot_settings_language("ru")
    team = Team.objects.create(
        trigger="lang-en-flow", internal_channel_id="C_INT_LANG_EN_FLOW", created_by="t", language="en"
    )

    monkeypatch.setattr(create_request, "_resolve_duty_best_effort", lambda *a, **k: "")

    class _Prof:
        name = "Alice"
        department = ""

    monkeypatch.setattr(create_request, "fetch_author_profile", lambda *a, **k: _Prof())
    monkeypatch.setattr(answer, "_user_in_internal_channel", lambda *a, **k: True)

    client = MagicMock()
    client.chat_postMessage.return_value = {"ts": "9.9"}
    client.chat_postEphemeral.return_value = {"ok": True}
    client.views_open.return_value = {"view": {"id": "V1"}}

    payload = {
        "team_id": team.id,
        "channel": "C_SRC",
        "thread_ts": "100.1",
        "invocation_ts": "100.1",
        "author": "U_AUTHOR",
        "tail": "help me",
    }

    # 1) The create action opens the request modal.
    create_button_body = {
        "trigger_id": "T1",
        "actions": [{"value": encode_payload(payload)}],
        "response_url": "",
    }
    create_request.handle_create_button(MagicMock(), create_button_body, client)
    modal_view = client.views_open.call_args.kwargs["view"]
    assert modal_view["title"]["text"] == "New request"  # Localized modal title.
    _assert_no_cyrillic([client.views_open.call_args], label="create modal")

    # 2) Submit creates the request, confirms to the author, and posts an internal card.
    submit_view = {
        "state": {"values": {}},
        "private_metadata": encode_payload(payload),
    }
    create_request.handle_create_submit(MagicMock(), {}, submit_view, client)
    req = Request.objects.get(team=team)
    _assert_no_cyrillic(client.chat_postMessage.call_args_list, label="create submit")

    # 3) The answer action opens the reply modal.
    client.views_open.reset_mock()
    answer_button_body = {
        "trigger_id": "T2",
        "user": {"id": "U_RESP"},
        "actions": [{"value": str(req.id)}],
    }
    answer.handle_answer_button(MagicMock(), answer_button_body, client)
    _assert_no_cyrillic([client.views_open.call_args], label="answer modal")

    # 4) Submitting the answer posts in the source thread on behalf of the team.
    client.chat_postMessage.reset_mock()
    answer_view = {
        "state": {
            "values": {ANSWER_TEXT_BLOCK: {ANSWER_TEXT_ACTION: {"value": "reply text"}}}
        },
        "private_metadata": encode_payload(
            {"request_id": req.id, "internal_thread_ts": req.internal_thread_ts}
        ),
    }
    answer.handle_answer_submit(
        MagicMock(), {"user": {"id": "U_RESP"}}, answer_view, client
    )
    req.refresh_from_db()
    _assert_no_cyrillic(client.chat_postMessage.call_args_list, label="answer submit")

    # 5) Deleting the source message posts a notice in the internal thread.
    client.chat_postMessage.reset_mock()
    edits.handle_message_deleted(
        {"channel": "C_SRC", "deleted_ts": payload["thread_ts"]}, client
    )
    client.chat_postMessage.assert_called_once()
    delete_text = client.chat_postMessage.call_args.kwargs["text"]
    assert delete_text == "The source message was deleted by the author."
    _assert_no_cyrillic(client.chat_postMessage.call_args_list, label="edits delete notice")


def test_team_language_reaches_mirror_closed_thread_notice():
    """A closed request thread receives the localized reopening notice."""
    from bolt.handlers import mirror
    from core.models import Request, RequestStatus, Team

    _set_bot_settings_language("ru")
    team = Team.objects.create(
        trigger="lang-en-mirror", internal_channel_id="C_INT_LANG_EN_MIRROR", created_by="t", language="en"
    )
    Request.objects.create(
        team=team,
        source_channel_id="C_SRC2",
        source_root_ts="500.1",
        source_invocation_ts="500.1",
        internal_thread_ts="600.1",
        author_user_id="U_AUTH",
        question_text="q",
        status=RequestStatus.CLOSED,
    )

    client = MagicMock()
    event = {
        "channel": "C_SRC2",
        "channel_type": "channel",
        "ts": "500.2",
        "thread_ts": "500.1",
        "user": "U1",
        "text": "still here",
    }

    mirror.handle_possible_mirror(event, client)

    client.chat_postMessage.assert_called_once()
    _assert_no_cyrillic(
        [client.chat_postMessage.call_args], label="mirror closed-thread notice"
    )


def _admin_fields(model):
    """Field names an admin actually renders — explicit `fieldsets` win over
    the model, so a field missing there is invisible in the UI."""
    from django.contrib import admin

    model_admin = admin.site._registry[model]
    names: list[str] = []
    for _title, opts in model_admin.fieldsets or ():
        names.extend(opts.get("fields", ()))
    return names


def test_global_bot_language_is_editable_in_admin():
    """English is the default, not the only mode. The field existed on the
    model but was missing from the admin fieldsets, so the only way to change
    the language was the BOT_LANGUAGE environment variable — out of reach for
    anyone without deploy access."""
    from core.models import BotSettings

    assert "language" in _admin_fields(BotSettings)


def test_per_team_bot_language_is_editable_in_admin():
    """Per-team override is useless if nobody can set it."""
    from core.models import Team

    assert "language" in _admin_fields(Team)
