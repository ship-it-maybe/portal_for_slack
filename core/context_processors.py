"""Add sign-in and initial account links to the admin templates."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.http import HttpRequest
from django.urls import reverse


def admin_sso(_request: HttpRequest) -> dict[str, Any]:
    return {"sso_login_url": getattr(settings, "ADMIN_SSO_LOGIN_URL", "") or ""}


def admin_bootstrap(request: HttpRequest) -> dict[str, Any]:
    """Expose the setup link only while no superuser exists."""
    if request.path != reverse("admin:login"):
        return {"first_run_url": ""}

    from django.contrib.auth import get_user_model

    if get_user_model()._default_manager.filter(is_superuser=True).exists():
        return {"first_run_url": ""}
    return {"first_run_url": reverse("admin_first_run")}


def admin_navigation(request: HttpRequest) -> dict[str, str]:
    """The logo and the Home breadcrumb return to the same team as the menu."""
    from core.admin_order import navigation_team_id

    home = reverse("admin:index")
    if request.path.startswith(home) and getattr(request.user, "is_staff", False):
        team_id = navigation_team_id(request)
        if team_id is not None:
            home += f"?team={team_id}"
    return {"admin_home_url": home}
