import pytest

from core.models import BotSettings

pytestmark = pytest.mark.django_db


def test_botsettings_singleton_pk():
    bs = BotSettings.load()
    assert bs.pk == 1

    # save() always pins pk=1 — a second row never appears.
    other = BotSettings(trigger_prefix="?")
    other.save()
    assert other.pk == 1
    assert BotSettings.objects.count() == 1
    assert BotSettings.load().trigger_prefix == "?"


def test_seed_row_exists_from_migration():
    # Data migration 0005_seed_botsettings creates the pk=1 row.
    assert BotSettings.objects.filter(pk=1).exists()


def test_load_is_idempotent():
    a = BotSettings.load()
    b = BotSettings.load()
    assert a.pk == b.pk == 1
    assert BotSettings.objects.count() == 1
