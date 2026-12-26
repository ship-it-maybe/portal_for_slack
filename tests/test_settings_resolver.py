from unittest.mock import patch

import pytest

from core.services import settings_resolver as sr

pytestmark = pytest.mark.django_db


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


def test_precedence_team_over_global():
    _set_global(sla_normal_hours=24)
    team = _make_team(sla_normal_hours=5)

    assert sr.get_setting("sla_normal_hours", team) == 5
    assert sr.get_setting("sla_normal_hours", None) == 24


def test_precedence_global_over_env(settings):
    settings.SLA_NORMAL_HOURS = 99  # The environment fallback must not beat global.
    _set_global(sla_normal_hours=12)

    assert sr.get_setting("sla_normal_hours") == 12


def test_env_fallback_when_no_botsettings(settings):
    from core.models import BotSettings

    settings.SLA_NORMAL_HOURS = 77
    BotSettings.objects.all().delete()  # post_delete → bump_version()

    assert sr.get_setting("sla_normal_hours") == 77


def test_global_only_field_ignores_team_override():
    _set_global(retention_days=90)
    team = _make_team()
    # retention_days is global-only; there is no applicable per-team value.
    assert sr.get_setting("retention_days", team) == 90


def test_skip_weekends_tristate():
    _set_global(skip_weekends=True)
    team_false = _make_team(trigger="tf", internal_channel_id="CF", skip_weekends=False)
    team_inherit = _make_team(trigger="ti", internal_channel_id="CI", skip_weekends=None)

    # Explicit False overrides global True and is not confused with inheritance.
    assert sr.get_setting("skip_weekends", team_false) is False
    # None inherits the global True value.
    assert sr.get_setting("skip_weekends", team_inherit) is True


def test_cache_invalidation_on_save():
    _set_global(sla_normal_hours=10)
    assert sr.get_setting("sla_normal_hours") == 10  # Warm the cache.

    _set_global(sla_normal_hours=20)  # signal → bump_version
    assert sr.get_setting("sla_normal_hours") == 20


def test_candidate_prefixes_include_team_overrides():
    _set_global(trigger_prefix="!")
    assert sr.get_candidate_prefixes() == ["!"]

    _make_team(trigger="px", internal_channel_id="CPX", trigger_prefix="??")
    # Team post_save bumps the namespace version, invalidating the prefix set.
    prefixes = sr.get_candidate_prefixes()
    assert set(prefixes) == {"!", "??"}
    # Longer prefixes come first so they take priority in the regular expression.
    assert prefixes.index("??") < prefixes.index("!")


def test_get_trigger_prefix_team_override():
    _set_global(trigger_prefix="!")
    team = _make_team(trigger_prefix="?")
    assert sr.get_trigger_prefix(team) == "?"
    assert sr.get_trigger_prefix(None) == "!"


def test_unknown_setting_raises():
    with pytest.raises(KeyError):
        sr.get_setting("does_not_exist")


def test_version_l1_cache_avoids_redis_get_within_ttl():
    """Two lookups within the L1 TTL perform one Redis namespace-version read."""
    _set_global(sla_normal_hours=10)  # Warm the cache; bump_version clears L1.

    with patch.object(sr.cache, "get", wraps=sr.cache.get) as spy_get:
        sr.get_setting("sla_normal_hours")
        sr.get_setting("sla_normal_hours")
        version_gets = [c for c in spy_get.call_args_list if c.args[0] == sr._VERSION_KEY]
        assert len(version_gets) == 1


def test_version_l1_cache_expires_after_ttl():
    """After L1 expiry, read the version from Redis using monotonic time."""
    _set_global(sla_normal_hours=10)

    sr.get_setting("sla_normal_hours")  # Warm L1.
    # Simulate expiry by moving the L1 timestamp into the past.
    sr._l1_version_at -= sr._L1_TTL_SEC + 1

    with patch.object(sr.cache, "get", wraps=sr.cache.get) as spy_get:
        sr.get_setting("sla_normal_hours")
        version_gets = [c for c in spy_get.call_args_list if c.args[0] == sr._VERSION_KEY]
        assert len(version_gets) == 1


def test_bump_version_resets_l1_immediately():
    """bump_version() in this process must clear L1 without waiting for its TTL."""
    _set_global(sla_normal_hours=10)
    sr.get_setting("sla_normal_hours")  # Warm L1.
    assert sr._l1_version is not None

    sr.bump_version()
    assert sr._l1_version is None  # L1 is cleared immediately rather than by TTL.
