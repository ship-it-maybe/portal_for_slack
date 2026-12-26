"""Injecting the Redis password into the connection URL (core.settings.redis_url)."""

from core.settings.redis_url import redis_auth_configured, with_redis_password


def test_no_password_passthrough():
    assert with_redis_password("redis://h:6379/1", "") == "redis://h:6379/1"
    assert with_redis_password("redis://h:6379/1", None) == "redis://h:6379/1"


def test_injects_password_with_empty_username():
    # requirepass without ACL — colon before the password, empty username.
    assert with_redis_password("redis://h:6379/1", "secret") == "redis://:secret@h:6379/1"


def test_preserves_db_and_port():
    assert with_redis_password("redis://cache-host:6380/0", "pw") == "redis://:pw@cache-host:6380/0"


def test_url_encodes_special_chars():
    # A password with URL-reserved characters must not break the URL.
    out = with_redis_password("redis://h:6379/0", "p@ss/w:rd#7")
    assert out == "redis://:p%40ss%2Fw%3Ard%237@h:6379/0"


def test_does_not_double_inject_when_creds_present():
    assert with_redis_password("redis://:existing@h:6379/1", "new") == "redis://:existing@h:6379/1"
    assert with_redis_password("redis://user:pw@h:6379/1", "new") == "redis://user:pw@h:6379/1"


def test_ipv6_host_keeps_brackets():
    # An IPv6 literal in the URL must keep its [ ] (otherwise netloc is invalid).
    assert with_redis_password("redis://[::1]:6379/0", "pw") == "redis://:pw@[::1]:6379/0"


def test_env_fallback(monkeypatch):
    monkeypatch.setenv("REDIS_PASSWORD", "envpw")
    assert with_redis_password("redis://h:6379/1") == "redis://:envpw@h:6379/1"


def test_env_unset_passthrough(monkeypatch):
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    assert with_redis_password("redis://h:6379/1") == "redis://h:6379/1"


def test_redis_auth_configured_true(monkeypatch):
    monkeypatch.setenv("REDIS_PASSWORD", "secret")
    assert redis_auth_configured() is True


def test_redis_auth_configured_false_when_unset(monkeypatch):
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    assert redis_auth_configured() is False


def test_redis_auth_configured_false_when_empty(monkeypatch):
    monkeypatch.setenv("REDIS_PASSWORD", "")
    assert redis_auth_configured() is False
