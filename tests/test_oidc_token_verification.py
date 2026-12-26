"""The real OIDC token verifier must keep working after PyJWT security updates."""

import json
from time import time
from unittest.mock import Mock, patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.exceptions import SuspiciousOperation
from django.test import override_settings

from core.auth_backends import OIDCBackend


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def token_verifier(signing_key):
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    jwk.update(kid="test-key", alg="RS256", use="sig")
    response = Mock()
    response.json.return_value = {"keys": [jwk]}
    with override_settings(
        OIDC_RP_CLIENT_ID="test-client", OIDC_RP_CLIENT_SECRET="test-secret",
        OIDC_RP_SIGN_ALGO="RS256", OIDC_RP_IDP_SIGN_KEY=None,
        OIDC_OP_TOKEN_ENDPOINT="https://oidc.example.test/token",
        OIDC_OP_USER_ENDPOINT="https://oidc.example.test/userinfo",
        OIDC_OP_JWKS_ENDPOINT="https://oidc.example.test/keys",
        OIDC_USE_NONCE=True, OIDC_ALLOW_UNSECURED_JWT=False,
    ), patch("mozilla_django_oidc.auth.requests.get", return_value=response):
        yield OIDCBackend()


def _token(key, **claims):
    return jwt.encode(
        {"sub": "test-user", "nonce": "test-nonce", "exp": int(time()) + 120, **claims},
        key, algorithm="RS256", headers={"kid": "test-key"},
    )


def test_oidc_accepts_valid_rs256_token_via_real_jwks_verifier(token_verifier, signing_key):
    """Exercise PyJWK and signature verification rather than mocking verify_token."""
    claims = token_verifier.verify_token(_token(signing_key), nonce="test-nonce")
    assert claims["sub"] == "test-user"


def test_oidc_rejects_another_signing_key(token_verifier):
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(SuspiciousOperation, match="verification failed"):
        token_verifier.verify_token(_token(other_key), nonce="test-nonce")


def test_oidc_rejects_wrong_nonce(token_verifier, signing_key):
    with pytest.raises(SuspiciousOperation, match="Nonce"):
        token_verifier.verify_token(_token(signing_key), nonce="other-nonce")


def test_oidc_rejects_unsigned_token(token_verifier):
    token = jwt.encode({"sub": "test-user"}, "", algorithm="none", headers={"kid": "test-key"})
    with pytest.raises(SuspiciousOperation):
        token_verifier.verify_token(token)
