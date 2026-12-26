import os

_STATEMENT_TIMEOUT_MS = os.getenv("DB_STATEMENT_TIMEOUT_MS", "30000")

_DB_OPTIONS = {
    "connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "10")),
    "options": f"-c statement_timeout={_STATEMENT_TIMEOUT_MS}",
}

if os.getenv("DB_SSLMODE"):
    _DB_OPTIONS["sslmode"] = os.environ["DB_SSLMODE"]
if os.getenv("DB_SSLROOTCERT"):
    _DB_OPTIONS["sslrootcert"] = os.environ["DB_SSLROOTCERT"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("DB_NAME", "portal"),
        "USER": os.getenv("DB_USER", "portal"),
        "PASSWORD": os.getenv("DB_PASSWORD", ""),
        "HOST": os.getenv("DB_HOST", "127.0.0.1"),
        "PORT": os.getenv("DB_PORT", "5432"),
        "CONN_MAX_AGE": int(os.getenv("DB_CONN_MAX_AGE", "0")),
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": _DB_OPTIONS,
    }
}
