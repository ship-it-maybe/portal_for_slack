"""Create a local administrator on first migration if credentials are configured."""

from __future__ import annotations

import os
from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand


_PASSWORD_TEMPLATE_MARKERS = ("change-me", "changeme")


class Command(BaseCommand):
    help = "Create the superuser from DJANGO_SUPERUSER_* env if absent (idempotent, quiet)."

    def handle(self, *args: Any, **options: Any) -> None:
        user_model = get_user_model()
        username_field = user_model.USERNAME_FIELD

        username = os.getenv("DJANGO_SUPERUSER_USERNAME")
        password = os.getenv("DJANGO_SUPERUSER_PASSWORD")
        if not username or not password:
            self.stdout.write(
                "superuser bootstrap: DJANGO_SUPERUSER_USERNAME/PASSWORD unset, skipping"
            )
            return

        if any(marker in password.lower() for marker in _PASSWORD_TEMPLATE_MARKERS):
            self.stdout.write(
                "superuser bootstrap: DJANGO_SUPERUSER_PASSWORD looks like a "
                "template placeholder, refusing to create '"
                f"{username}' — set a real password"
            )
            return

        if user_model._default_manager.filter(**{username_field: username}).exists():
            self.stdout.write(
                f"superuser bootstrap: '{username}' already present, skipping"
            )
            return

        email = os.getenv("DJANGO_SUPERUSER_EMAIL", "")
        user_model._default_manager.create_superuser(
            username=username, email=email, password=password
        )
        self.stdout.write(f"superuser bootstrap: created '{username}'")
