"""OIDCBackend (corporate dex): matching/creating a Django user by (issuer, sub).

New users are created with is_staff=False — a corporate login does NOT
grant admin access by itself; the grant is issued explicitly. An existing
user already linked to (issuer, sub) via `OIDCIdentity` keeps their rights.

Previously matching went by email alone (without checking email_verified) —
a provider with `email_verified=false` could impersonate an existing
privileged local user. Now: email_verified must be strictly `True`, and the
user link is by (issuer, sub), not by email. `sub` comes from the claims
dict (the userinfo-endpoint response passed in by mozilla_django_oidc);
`issuer` comes from `settings.OIDC_OP_ISSUER` (the single configured
provider), not from claims — the userinfo response is a plain HTTP JSON
payload, not a signature-verified token, so an `iss` claim in it is neither
guaranteed nor trustworthy (see `core.auth_backends.OIDCBackend.verify_claims`).
"""

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings

from core.auth_backends import OIDCBackend
from core.models import OIDCIdentity

# OIDCAuthenticationBackend.__init__ reads these settings — set them for the instance.
_ISSUER = "https://dex.example"
_OIDC_SETTINGS = dict(
    OIDC_RP_CLIENT_ID="cid",
    OIDC_RP_CLIENT_SECRET="secret",
    OIDC_OP_AUTHORIZATION_ENDPOINT="https://dex.example/auth",
    OIDC_OP_TOKEN_ENDPOINT="https://dex.example/token",
    OIDC_OP_USER_ENDPOINT="https://dex.example/userinfo",
    OIDC_OP_JWKS_ENDPOINT="https://dex.example/keys",
    OIDC_OP_ISSUER=_ISSUER,
)

User = get_user_model()


def _claims(**overrides):
    # Shape of a real userinfo-endpoint JSON response (mozilla_django_oidc's
    # get_userinfo()) — deliberately no "iss": OIDC Core doesn't require it
    # there, and Google/Okta/Entra don't send it in practice.
    base = {
        "email": "user@example.com",
        "email_verified": True,
        "sub": "sub-123",
    }
    base.update(overrides)
    return base


@override_settings(**_OIDC_SETTINGS)
def test_verify_claims_requires_email():
    backend = OIDCBackend()
    assert backend.verify_claims(_claims()) is True
    assert backend.verify_claims(_claims(email="")) is False
    assert backend.verify_claims({}) is False


@override_settings(**_OIDC_SETTINGS)
def test_verify_claims_rejects_missing_or_false_email_verified():
    """A provider with `email_verified=false` (or missing that claim
    entirely) must not be granted access — previously only the presence of
    an email string was checked."""
    backend = OIDCBackend()
    assert backend.verify_claims(_claims(email_verified=False)) is False
    claims_without_flag = _claims()
    del claims_without_flag["email_verified"]
    assert backend.verify_claims(claims_without_flag) is False
    # A string "false"/1/etc. also doesn't count: needs to be literally True.
    assert backend.verify_claims(_claims(email_verified="true")) is False


@override_settings(**_OIDC_SETTINGS)
def test_verify_claims_requires_sub():
    backend = OIDCBackend()
    assert backend.verify_claims(_claims(sub="")) is False


@pytest.mark.django_db
@override_settings(**_OIDC_SETTINGS)
def test_create_user_has_no_admin_access():
    backend = OIDCBackend()
    user = backend.create_user(_claims(email="New.User@example.com", name="New User"))

    assert user.email == "New.User@example.com"
    assert user.is_staff is False  # admin access is not auto-granted
    assert user.is_active is True
    assert user.has_usable_password() is False  # an OIDC user has no local password
    assert user.first_name == "New"
    assert user.last_name == "User"


@pytest.mark.django_db
@override_settings(**_OIDC_SETTINGS)
def test_create_user_records_issuer_sub_identity():
    """Creating a user must record the (issuer, sub) link — otherwise the
    next login by the same identity won't match and will create a duplicate."""
    backend = OIDCBackend()
    user = backend.create_user(_claims(sub="sub-abc"))

    identity = OIDCIdentity.objects.get(user=user)
    assert identity.issuer == _ISSUER
    assert identity.sub == "sub-abc"


@pytest.mark.django_db
@override_settings(**_OIDC_SETTINGS)
def test_filter_matches_by_issuer_and_sub_not_by_email():
    """The heart of the fix: an existing PRIVILEGED user with email X, but
    WITHOUT an OIDCIdentity link, does not match by email on an OIDC login
    with the same email. Matching only happens via the explicit (issuer, sub)
    link created by `create_user`."""
    existing = User.objects.create_user("boss", email="boss@example.com", is_staff=True)
    backend = OIDCBackend()

    # Same email, but the user never logged in via OIDC — no link exists.
    matched = list(backend.filter_users_by_claims(_claims(email="boss@example.com")))
    assert matched == []

    # After an explicit (issuer, sub) link is added to the existing user — it matches.
    OIDCIdentity.objects.create(user=existing, issuer=_ISSUER, sub="sub-boss")
    matched = list(backend.filter_users_by_claims(_claims(email="boss@example.com", sub="sub-boss")))
    assert matched == [existing]

    assert backend.filter_users_by_claims({}).count() == 0
    assert list(backend.filter_users_by_claims(_claims(sub="unknown-sub"))) == []


@pytest.mark.django_db
@override_settings(**_OIDC_SETTINGS)
def test_filter_does_not_match_same_sub_under_different_issuer():
    """(issuer, sub) is a composite identifier: the same `sub` recorded under
    one configured OP must not match a login against a differently
    configured OP. `issuer` comes from `settings.OIDC_OP_ISSUER` (this app
    talks to one provider per deployment), so simulate "a different OP" by
    overriding that setting for the lookup, not by injecting an `iss` claim
    (the userinfo response doesn't reliably carry one — see `_claims`)."""
    existing = User.objects.create_user("boss", email="boss@example.com", is_staff=True)
    OIDCIdentity.objects.create(user=existing, issuer=_ISSUER, sub="sub-boss")
    backend = OIDCBackend()

    with override_settings(OIDC_OP_ISSUER="https://other.example"):
        matched = list(backend.filter_users_by_claims(_claims(sub="sub-boss")))
    assert matched == []


@pytest.mark.django_db
@override_settings(**_OIDC_SETTINGS)
def test_repeat_login_matches_same_user_via_recorded_identity():
    """End-to-end: the first login creates a user+link, a second login with
    the same (issuer, sub) matches the SAME user instead of creating a duplicate."""
    backend = OIDCBackend()
    claims = _claims(sub="sub-repeat")

    created = backend.create_user(claims)
    matched = list(backend.filter_users_by_claims(claims))

    assert matched == [created]
