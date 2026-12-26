import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

_startup_logger = logging.getLogger("support_comms")


def _derive_oidc_issuer(*endpoints: str) -> str:
    """Derive the OIDC issuer (scheme://host[:port]) from configured endpoint
    URLs when OIDC_OP_ISSUER itself is not set.

    For a spec-compliant provider the issuer IS the shared base URL of its
    endpoints — so a deploy that already has the token/authorization
    endpoints configured doesn't need a brand-new required variable just to
    restate the same origin. Returns "" if no endpoint parses or the given
    endpoints disagree on origin (ambiguous — fail closed, let the caller's
    missing-var check raise).
    """
    origins = set()
    for endpoint in endpoints:
        endpoint = (endpoint or "").strip()
        if not endpoint:
            continue
        parsed = urlsplit(endpoint)
        if parsed.scheme and parsed.netloc:
            origins.add(f"{parsed.scheme}://{parsed.netloc}")
    if len(origins) == 1:
        return origins.pop()
    return ""

SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-change-me")
# Distinguish an explicit production setting from a settings import during an image build.
_DEBUG_ENV = os.getenv("DEBUG")
DEBUG = (_DEBUG_ENV or "False").lower() in ["true", "1"]

_ALLOWED_HOSTS_ENV = os.getenv("ALLOWED_HOSTS", "")
ALLOWED_HOSTS = [h.strip() for h in _ALLOWED_HOSTS_ENV.split(",") if h.strip()] or [
    "localhost",
    "127.0.0.1",
]
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "admin"}
USE_X_FORWARDED_HOST = True
CSRF_TRUSTED_ORIGINS = [
    o.strip()
    for o in os.getenv(
        "CSRF_TRUSTED_ORIGINS", "https://portal-for-slack.example.com"
    ).split(",")
    if o.strip()
]

_CONFIG_APP_ENV_PROD = os.getenv("CONFIG_APP_ENV", "").strip().lower() == "prod"
_DEV_INSECURE = os.getenv("DEV_INSECURE", "").strip().lower() in ("1", "true", "yes")
_DEBUG_EXPLICITLY_SET = _DEBUG_ENV is not None and _DEBUG_ENV.strip() != ""
IS_PROD = (
    (_DEBUG_EXPLICITLY_SET and not DEBUG) or _CONFIG_APP_ENV_PROD
) and not _DEV_INSECURE
_SECRET_KEY_TEMPLATE_MARKERS = ("change-me", "changeme", "dev-secret")
# len(secrets.token_urlsafe(32)) == 43 — the standard "generate me a real one"
# command below. A short/plain value (a real word, a short phrase) passed the
# denylist above just fine as long as it didn't literally contain one of the
# 3 known placeholder substrings — `SECRET_KEY=real-key` is not a template
# marker, but it isn't a secret either. Length + character-class variety is a
# cheap, dependency-free floor that a genuinely random key clears trivially
# and a typed-by-hand value almost never does by accident.
_SECRET_KEY_MIN_LENGTH = 43
_SECRET_KEY_GENERATE_CMD = (
    'python -c "import secrets; print(secrets.token_urlsafe(32))"'
)
if IS_PROD:
    # Known-placeholder check: hard fail. This is unchanged from before the
    # length/variety bar below existed — any already-deployed environment
    # cleared it already (it wasn't literally the shipped default), so
    # tightening it further here carries no risk of breaking a working
    # deploy the way OIDC_OP_ISSUER did.
    if any(marker in SECRET_KEY.lower() for marker in _SECRET_KEY_TEMPLATE_MARKERS):
        raise RuntimeError(
            "SECRET_KEY is too weak (it's a known template placeholder) — "
            "hardening is on by default outside DEBUG=True. Generate a real "
            f"one: `{_SECRET_KEY_GENERATE_CMD}`, set it via env/secret store, "
            "or DEV_INSECURE=1 for local debugging."
        )
    _secret_key_entropy_reason: str | None = None
    if len(SECRET_KEY) < _SECRET_KEY_MIN_LENGTH:
        _secret_key_entropy_reason = (
            f"it's only {len(SECRET_KEY)} characters "
            f"(recommended at least {_SECRET_KEY_MIN_LENGTH} — low entropy)"
        )
    elif sum(
        (
            any(c.islower() for c in SECRET_KEY),
            any(c.isupper() for c in SECRET_KEY),
            any(c.isdigit() for c in SECRET_KEY),
            any(not c.isalnum() for c in SECRET_KEY),
        )
    ) < 3:
        _secret_key_entropy_reason = (
            "it doesn't look random (not enough of a mix of lower/upper/"
            "digit/symbol characters — looks like a plain word or phrase, "
            "not a generated secret)"
        )
    if _secret_key_entropy_reason:
        _startup_logger.warning(
            "SECRET_KEY looks weak (%s). Not blocking startup because this "
            "check is stricter than earlier versions and an already-deployed "
            "secret may predate it — generate a stronger one to silence this "
            "warning: `%s`.",
            _secret_key_entropy_reason,
            _SECRET_KEY_GENERATE_CMD,
        )
    if not _ALLOWED_HOSTS_ENV.strip() or "*" in ALLOWED_HOSTS:
        raise RuntimeError(
            "ALLOWED_HOSTS is required and cannot be '*' outside DEBUG=True "
            "(hardening is on by default) — set specific hosts via env/configmap, "
            "or DEV_INSECURE=1 for local debugging."
        )
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    # Local Compose uses loopback HTTP. Public hosts must terminate TLS at the proxy.
    if set(ALLOWED_HOSTS) - _LOOPBACK_HOSTS:
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
        SECURE_SSL_REDIRECT = True
        SECURE_HSTS_SECONDS = 31536000
        SECURE_HSTS_INCLUDE_SUBDOMAINS = True
        SECURE_HSTS_PRELOAD = True
        # kubelet probes hit HTTP on the pod IP without the gateway's Host header —
        # otherwise SECURE_SSL_REDIRECT gives them a 301 (ProbeWarning, healthz/readyz bypassing TLS).
        SECURE_REDIRECT_EXEMPT = [r"^healthz$", r"^readyz$"]

ROOT_URLCONF = "core.urls"
WSGI_APPLICATION = "core.wsgi.application"

SILENCED_SYSTEM_CHECKS = ["models.W042", "admin.E408"]

STATIC_URL = "/static/"
STATIC_ROOT = os.path.join(BASE_DIR, "static")
STATICFILES_DIRS = [os.path.join(BASE_DIR, "static_src")]
# whitenoise serves static directly from the gunicorn process (no nginx/CDN).
# CompressedStaticFilesStorage — without the Manifest variant: a manifest
# mismatch gives a 500 on static assets, the conservative variant just
# doesn't hash filenames.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

TIME_ZONE = "UTC"

LANGUAGE_CODE = os.getenv("ADMIN_LANGUAGE", "en-us")

USE_I18N = True
USE_L10N = True
USE_TZ = True

LANGUAGES = [
    ("ru", "Русский"),
    ("en", "English"),
]
LOCALE_PATHS = [os.path.join(BASE_DIR, "locale")]

# Fall back to English for an unrecognized language code.
_admin_language_base = LANGUAGE_CODE.split("-")[0].lower()
_valid_language_codes = {code for code, _ in LANGUAGES}
if _admin_language_base not in _valid_language_codes:
    raise ImproperlyConfigured(
        f"ADMIN_LANGUAGE={LANGUAGE_CODE!r} is not supported — available: "
        + ", ".join(sorted(_valid_language_codes))
        + "."
    )

DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

OIDC_ENABLED = bool(os.getenv("OIDC_RP_CLIENT_ID", "").strip())

INSTALLED_APPS = (
    DJANGO_APPS + ["core"] + (["mozilla_django_oidc"] if OIDC_ENABLED else [])
)

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
]

AUTHENTICATION_BACKENDS = (
    ["core.auth_backends.OIDCBackend"] if OIDC_ENABLED else []
) + [
    "core.auth_backends.EmailOrUsernameModelBackend",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Right after SecurityMiddleware — whitenoise's recommendation; serves
    # static from the gunicorn process (see STORAGES below, collectstatic in Dockerfile).
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [os.path.join(BASE_DIR, "templates")],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.admin_sso",
                "core.context_processors.admin_navigation",
                "core.context_processors.admin_bootstrap",
            ],
        },
    },
]

if OIDC_ENABLED:
    OIDC_RP_CLIENT_ID = os.getenv("OIDC_RP_CLIENT_ID", "")
    OIDC_RP_CLIENT_SECRET = os.getenv("OIDC_RP_CLIENT_SECRET", "")
    OIDC_OP_AUTHORIZATION_ENDPOINT = os.getenv("OIDC_OP_AUTHORIZATION_ENDPOINT", "")
    OIDC_OP_TOKEN_ENDPOINT = os.getenv("OIDC_OP_TOKEN_ENDPOINT", "")
    OIDC_OP_USER_ENDPOINT = os.getenv("OIDC_OP_USER_ENDPOINT", "")
    OIDC_OP_JWKS_ENDPOINT = os.getenv("OIDC_OP_JWKS_ENDPOINT", "")
    # Use the exact issuer from the discovery document, including any path prefix.
    OIDC_OP_ISSUER = os.getenv("OIDC_OP_ISSUER", "").strip()
    if not OIDC_OP_ISSUER:
        OIDC_OP_ISSUER = _derive_oidc_issuer(
            OIDC_OP_TOKEN_ENDPOINT, OIDC_OP_AUTHORIZATION_ENDPOINT
        )
        if OIDC_OP_ISSUER:
            _startup_logger.warning(
                "OIDC_OP_ISSUER is not set; derived %r from the configured "
                "OIDC endpoints. Set it explicitly (see "
                "<issuer>/.well-known/openid-configuration, field `issuer`) "
                "to silence this warning and guard against endpoint typos.",
                OIDC_OP_ISSUER,
            )
    _missing_oidc_endpoints = [
        _name
        for _name, _value in (
            ("OIDC_OP_AUTHORIZATION_ENDPOINT", OIDC_OP_AUTHORIZATION_ENDPOINT),
            ("OIDC_OP_TOKEN_ENDPOINT", OIDC_OP_TOKEN_ENDPOINT),
            ("OIDC_OP_USER_ENDPOINT", OIDC_OP_USER_ENDPOINT),
            ("OIDC_OP_JWKS_ENDPOINT", OIDC_OP_JWKS_ENDPOINT),
            ("OIDC_OP_ISSUER", OIDC_OP_ISSUER),
        )
        if not _value.strip()
    ]
    if _missing_oidc_endpoints:
        raise ImproperlyConfigured(
            "OIDC is enabled (OIDC_RP_CLIENT_ID is set), but endpoints are "
            "missing: "
            + ", ".join(_missing_oidc_endpoints)
            + ". Take the values from the provider's discovery document "
            "(<issuer>/.well-known/openid-configuration, field `issuer` — "
            "for OIDC_OP_ISSUER), or unset OIDC_RP_CLIENT_ID to disable OIDC."
        )
    OIDC_RP_SIGN_ALGO = os.getenv("OIDC_RP_SIGN_ALGO", "RS256")
    OIDC_RP_SCOPES = os.getenv("OIDC_RP_SCOPES", "openid email profile")
    LOGIN_REDIRECT_URL = "/admin/"
    LOGOUT_REDIRECT_URL = "/admin/login/"

ADMIN_SSO_LOGIN_URL = os.getenv(
    "ADMIN_SSO_LOGIN_URL", "/oidc/authenticate/" if OIDC_ENABLED else ""
)

MIRROR_DELIVER_SYNC = os.getenv("MIRROR_DELIVER_SYNC", "").lower() in ("1", "true", "yes")
