"""Create the first administrator under a lock so concurrent signups cannot both succeed."""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.contrib.auth import get_user_model, login
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

User = get_user_model()


def superuser_exists() -> bool:
    return User._default_manager.filter(is_superuser=True).exists()


def _first_run_form_class():
    from core.admin import EmailUserCreationForm

    class FirstRunSuperuserForm(EmailUserCreationForm):

        def save(self, commit: bool = True) -> Any:
            user = super().save(commit=False)
            user.is_staff = True
            user.is_superuser = True
            if commit:
                user.save()
            return user

    return FirstRunSuperuserForm


def first_run_view(request: HttpRequest) -> HttpResponse:
    if superuser_exists():
        return redirect(reverse("admin:login"))

    form_class = _first_run_form_class()

    if request.method == "POST":
        form = form_class(request.POST)
        if form.is_valid():
            from core.models import BotSettings

            BotSettings.load()
            with transaction.atomic():
                BotSettings.objects.select_for_update().get(pk=1)
                if superuser_exists():
                    return redirect(reverse("admin:login"))
                user = form.save()
            login(request, user, backend="core.auth_backends.EmailOrUsernameModelBackend")
            return redirect(reverse("admin:index"))
    else:
        form = form_class()

    context = {
        **admin.site.each_context(request),
        "title": _("Create the first admin account"),
        "form": form,
    }
    return render(request, "admin/first_run.html", context)
