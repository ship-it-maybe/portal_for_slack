from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from core.health import healthz_view, readyz_view
from core.views_firstrun import first_run_view

urlpatterns = [
    path("readyz", readyz_view),
    path("healthz", healthz_view),
    path("i18n/", include("django.conf.urls.i18n")),
    path("admin/first-run/", first_run_view, name="admin_first_run"),
    path("admin/", admin.site.urls, name="admin"),
    path("", RedirectView.as_view(url="admin", permanent=False)),
]

# The registered callback must match exactly, including the absence of a trailing slash.
if settings.OIDC_ENABLED:
    from mozilla_django_oidc import views as oidc_views

    urlpatterns[:0] = [
        path(
            "oidc/callback",
            oidc_views.OIDCAuthenticationCallbackView.as_view(),
            name="oidc_authentication_callback",
        ),
        path(
            "oidc/authenticate/",
            oidc_views.OIDCAuthenticationRequestView.as_view(),
            name="oidc_authentication_init",
        ),
        path(
            "oidc/logout/",
            oidc_views.OIDCLogoutView.as_view(),
            name="oidc_logout",
        ),
    ]
