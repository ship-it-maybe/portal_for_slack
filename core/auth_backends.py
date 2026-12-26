"""Django authentication for local accounts and OpenID Connect."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from mozilla_django_oidc.auth import OIDCAuthenticationBackend

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractUser
    from django.db.models import QuerySet

logger = logging.getLogger("support_comms.auth")


class EmailOrUsernameModelBackend(ModelBackend):
    """Accept either a username or an email address for local sign-in."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        UserModel = get_user_model()
        if username is None:
            username = kwargs.get(UserModel.USERNAME_FIELD)
        if username is None or password is None:
            return None

        user = None
        if "@" in username:
            matches = list(UserModel._default_manager.filter(email__iexact=username))
            if len(matches) == 1:
                user = matches[0]
            elif len(matches) > 1:
                return None
        if user is None:
            try:
                user = UserModel._default_manager.get_by_natural_key(username)
            except UserModel.DoesNotExist:
                UserModel().set_password(password)
                return None

        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None


class OIDCBackend(OIDCAuthenticationBackend):
    """Associate a verified OpenID Connect identity with an admin account."""

    def verify_claims(self, claims: dict) -> bool:
        # The userinfo response can omit the issuer. Bind identities to the configured issuer.
        claims = claims or {}
        email = (claims.get("email") or "").strip()
        if not email:
            logger.warning("OIDC login rejected: no email claim")
            return False
        if claims.get("email_verified") is not True:
            logger.warning("OIDC login rejected: email_verified is not true (email=%s)", email)
            return False
        if not (claims.get("sub") or "").strip():
            logger.warning("OIDC login rejected: no sub claim (email=%s)", email)
            return False
        return True

    def filter_users_by_claims(self, claims: dict) -> QuerySet[AbstractUser]:
        claims = claims or {}
        issuer = (getattr(settings, "OIDC_OP_ISSUER", "") or "").strip()
        sub = (claims.get("sub") or "").strip()
        if not issuer or not sub:
            return self.UserModel.objects.none()
        return self.UserModel.objects.filter(
            oidc_identities__issuer=issuer, oidc_identities__sub=sub
        )

    def create_user(self, claims: dict) -> AbstractUser:
        from core.models import OIDCIdentity

        claims = claims or {}
        email = claims.get("email")
        issuer = (getattr(settings, "OIDC_OP_ISSUER", "") or "").strip()
        sub = (claims.get("sub") or "").strip()
        user = self.UserModel.objects.create_user(self.get_username(claims), email=email)
        user.is_staff = False
        user.is_active = True
        if name := (claims.get("name") or "").strip():
            first, _, last = name.partition(" ")
            user.first_name, user.last_name = first, last
        user.set_unusable_password()
        user.save()
        OIDCIdentity.objects.create(user=user, issuer=issuer, sub=sub)
        return user
