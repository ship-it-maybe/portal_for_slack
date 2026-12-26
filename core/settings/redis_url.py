"""Apply Redis authentication consistently to cache and broker URLs."""

import os
from urllib.parse import quote, urlsplit, urlunsplit


def with_redis_password(url: str, password: str | None = None) -> str:
    """Keep existing URL credentials intact."""
    if password is None:
        password = os.getenv("REDIS_PASSWORD")
    if not password:
        return url

    parts = urlsplit(url)
    if parts.username or parts.password:
        return url

    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    netloc = f":{quote(password, safe='')}@{host}{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def redis_auth_configured() -> bool:
    return bool(os.getenv("REDIS_PASSWORD"))
