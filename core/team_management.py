"""Task-oriented team configuration/access pages, registered by core.admin."""

from __future__ import annotations

import re
from copy import copy
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_lazy as _lazy
from django.views.decorators.http import require_http_methods

from core.admin_order import positive_id
from core.models import Request, RequestStatus, Team, TeamGroupMembership, TeamMembership
from core.services.analytics import scoped_teams
from core.services.settings_resolver import (
    TEAM_LEVEL_FIELDS, get_auto_close_clarify_hours, get_auto_close_hours,
    get_setting_with_source, get_trigger_prefix,
)
from core.services.trigger_parser import parse_trigger_any
from core.services.working_hours import compute_sla_deadline

_DELETE_SALT = "core.team-delete"


def is_slack_channel_id(value: str) -> bool:
    """Local format check; connection and bot membership need a separate check."""
    return re.fullmatch(r"[CG][A-Za-z0-9]+", value) is not None


class TeamRoutingForm(forms.ModelForm):
    """Shared by the task page and the full admin; never calls Slack."""

    class Meta:
        model = Team
        fields = "__all__"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.initial.setdefault("is_active", False)

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        # Keep existing routing editable and the emergency stop available.
        # Reactivation and newly entered values must satisfy today's rules.
        preserving_state = self.instance.pk and (self.instance.is_active or not cleaned.get("is_active"))
        candidate = copy(self.instance)
        candidate.trigger_prefix = cleaned.get("trigger_prefix", candidate.trigger_prefix)
        prefix = get_trigger_prefix(candidate)
        word = cleaned.get("trigger")
        if word:
            parsed = parse_trigger_any(f"{prefix}{word}", [prefix])
            valid = parsed is not None and parsed.at_start and parsed.trigger == word and not parsed.tail
            legacy = preserving_state and word == self.instance.trigger
            if not valid and not legacy:
                self.add_error("trigger", _(
                    "Use 1–32 lowercase Latin letters, digits, _ or -, with at least one letter and no prefix."
                ))
        channel = cleaned.get("internal_channel_id")
        if channel:
            legacy = preserving_state and channel == self.instance.internal_channel_id
            if not is_slack_channel_id(channel) and not legacy:
                self.add_error("internal_channel_id", _(
                    "Enter a Slack channel ID beginning with C or G, without a URL, # or spaces."
                ))
        return cleaned


class TeamForm(TeamRoutingForm):
    preview_start = forms.CharField(
        label=_lazy("Example request time in the team time zone"), required=False,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )
    preview_urgency = forms.ChoiceField(
        label=_lazy("Example request urgency"), required=False,
        choices=(("normal", _lazy("Normal")), ("urgent", _lazy("Urgent"))),
    )
    resolution_workflow = forms.TypedChoiceField(
        label=_lazy("When does the deadline stop?"),
        choices=(("False", _lazy("After an answer")), ("True", _lazy("After a confirmed solution"))),
        coerce=lambda value: str(value) == "True", required=False,
        help_text=Team._meta.get_field("resolution_workflow").help_text,
    )

    def clean_resolution_workflow(self) -> bool:
        return bool(self.cleaned_data["resolution_workflow"])

    auto_close_unanswered = forms.TypedChoiceField(
        label=_lazy("Close unanswered requests automatically"),
        choices=(("False", _lazy("No — keep unanswered questions open")),
                 ("True", _lazy("Yes — close after inactivity"))),
        coerce=lambda value: str(value) == "True", required=False,
        help_text=Team._meta.get_field("auto_close_unanswered").help_text,
    )

    def clean_auto_close_unanswered(self) -> bool:
        return bool(self.cleaned_data["auto_close_unanswered"])

    class Meta:
        model = Team
        fields = (
            "trigger", "internal_channel_id", "is_active", "language", "trigger_prefix",
            "resolution_workflow", "sla_normal_hours", "sla_urgent_hours",
            "work_day_start", "work_day_end", "skip_weekends",
            "auto_close_hours", "auto_close_clarify_hours", "auto_close_unanswered", "duty_tz", "duty_sheet_url",
            "rate_limit_per_user_per_min",
        )
        labels = {
            "trigger": _lazy("Team command word"),
            "internal_channel_id": _lazy("Team channel Slack ID"),
            "is_active": _lazy("Accept requests"),
            "duty_tz": _lazy("Duty time zone"),
            "language": _lazy("Bot language in Slack"),
            "sla_normal_hours": _lazy("Normal requests, working hours"),
            "sla_urgent_hours": _lazy("Urgent requests, working hours"),
            "auto_close_hours": _lazy("Hours before archiving"),
            "auto_close_clarify_hours": _lazy("Hours to wait for clarification in answer mode"),
            "trigger_prefix": _lazy("Command prefix"),
        }
        help_texts = {
            "trigger": _lazy("Command word without a prefix, for example it. This also identifies the team."),
            "internal_channel_id": _lazy(
                "Paste the Slack channel ID, for example C0123ABCDEF, not a link. Find it at the bottom of the "
                "channel details."),
            "duty_tz": _lazy("Use a time zone such as UTC or Europe/Paris for work hours and shifts."),
            "auto_close_hours": _lazy(
                "In solution mode this timer starts after resolution. "
                "In answer mode it starts after the last activity on an answered request. "
                "Zero closes them on the next check."),
            "auto_close_clarify_hours": _lazy(
                "Only requests awaiting clarification in answer mode use this timer. "
                "Zero closes them on the next check."),
            "work_day_start": _lazy("24-hour time, for example 09:00."),
            "work_day_end": _lazy("24-hour time, for example 18:00."),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # Existing links/integrations can still submit the original short form.
        # Only an explicitly blank new field resets a saved override.
        instance = kwargs.get("instance")
        if args and args[0] is not None and instance is not None:
            data = args[0].copy()
            for name in self.Meta.fields:
                original_fields = {"trigger", "internal_channel_id", "is_active", "duty_tz", "language"}
                if name not in data and name not in original_fields:
                    data[name] = getattr(instance, name)
            args = (data, *args[1:])
        super().__init__(*args, **kwargs)
        try:
            example_tz = ZoneInfo(self.instance.duty_tz or "UTC")
        except (ZoneInfoNotFoundError, ValueError):
            example_tz = ZoneInfo("UTC")
        self.initial.setdefault("preview_start", timezone.now().astimezone(example_tz).strftime("%Y-%m-%dT%H:%M"))
        self.fields["skip_weekends"].widget.choices = (
            ("unknown", _lazy("Inherit")), ("true", _lazy("Yes")), ("false", _lazy("No")),
        )
        language_field = cast(forms.ChoiceField, self.fields["language"])
        language_field.choices = [
            (value, label if value else _lazy("Inherit"))
            for value, label in cast(list[tuple[str, Any]], language_field.choices)
        ]
        sources = {"team": _("this team"), "global": _("global settings"), "server": _("server configuration")}
        for name in TEAM_LEVEL_FIELDS:
            value, source = get_setting_with_source(name, self.instance)
            if isinstance(value, bool):
                value = _("Yes") if value else _("No")
            elif value in (None, ""):
                value = _("Not set")
            help_text = self.fields[name].help_text
            self.fields[name].help_text = _(
                "%(help)s Leave empty to inherit. Current value: %(value)s (%(source)s)."
            ) % {"help": help_text if name in self.Meta.help_texts else "", "value": value, "source": sources[source]}

    def clean_duty_tz(self) -> str:
        value = self.cleaned_data["duty_tz"]
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise forms.ValidationError(_("Enter a valid time zone, such as UTC or Europe/Paris.")) from exc
        return str(value)

    def _post_clean(self) -> None:
        if self.data.get("action") != "preview":
            super()._post_clean()  # type: ignore[misc]  # Private ModelForm hook is absent from django-stubs.
            return
        # Model.clean probes changed Sheets URLs. A timing preview must never
        # contact a source or discard its unsaved value from the form.
        sheet_url = self.cleaned_data.get("duty_sheet_url", "")
        self.cleaned_data["duty_sheet_url"] = ""
        try:
            super()._post_clean()  # type: ignore[misc]
        finally:
            self.cleaned_data["duty_sheet_url"] = sheet_url
            self.instance.duty_sheet_url = sheet_url


def team_timing_example(team: Team, start: datetime, urgency: str = "normal") -> dict[str, Any]:
    """Preview the same working-hour deadline and elapsed-time thresholds as the worker."""
    tz = ZoneInfo(team.duty_tz)
    if start.tzinfo is None:
        start = start.replace(tzinfo=tz)
    start = start.astimezone(tz)
    elapsed_start = start.astimezone(UTC)
    hours = get_auto_close_hours(team)
    clarify_hours = get_auto_close_clarify_hours(team)
    return {
        "start": start, "time_zone": team.duty_tz,
        "deadline": compute_sla_deadline(urgency, team, start).astimezone(tz),
        "solution_mode": team.resolution_workflow,
        "close_threshold": None if team.resolution_workflow or not team.auto_close_unanswered else (
            elapsed_start + timedelta(hours=hours)).astimezone(tz),
        "answer_threshold": None if team.resolution_workflow else (
            elapsed_start + timedelta(hours=hours)).astimezone(tz),
        "clarify_threshold": None if team.resolution_workflow else (
            elapsed_start + timedelta(hours=clarify_hours)).astimezone(tz),
        "archive_threshold": (elapsed_start + timedelta(hours=hours)).astimezone(tz),
        "close_hours": hours, "clarify_hours": clarify_hours,
    }


def _form_sections(form: TeamForm) -> list[dict[str, Any]]:
    sections = (
        ("basic", _("Team and Slack"), _("Where requests are sent and how employees call the bot."),
         ("trigger", "trigger_prefix", "internal_channel_id", "duty_tz")),
        ("accepting", _("Request reception"), _("New teams start with requests disabled."),
         ("is_active", "language")),
        ("sla", _("Deadlines and working hours"), _("Both normal and urgent deadlines use working hours."),
         ("resolution_workflow", "sla_normal_hours", "sla_urgent_hours", "work_day_start", "work_day_end",
          "skip_weekends")),
        ("closing", _("Automatic closing"), _("Unanswered questions stay open unless automatic closing is enabled."),
         ("auto_close_unanswered", "auto_close_hours", "auto_close_clarify_hours")),
        ("duty", _(
            "Duty schedule sources"), _(
            "Paste a Google Sheets link here. Use Duty schedule to connect a calendar, "
            "check imports or assign someone for today."),
         ("duty_sheet_url",)),
        ("advanced", _("Additional settings"), "", ("rate_limit_per_user_per_min",)),
    )
    return [{"key": key, "title": title, "description": description, "fields": [form[name] for name in names],
             "open": any(form[name].errors for name in names)
             or key == "sla" and (form.data.get("action") == "preview" or bool(form.non_field_errors())
                                  or bool(form["preview_start"].errors) or bool(form["preview_urgency"].errors))}
            for key, title, description, names in sections]


def setup_permissions(user: Any) -> dict[str, bool]:
    """Actions on an already scoped team. These flags never grant membership."""
    return {
        "requests": user.has_perm("core.view_request") or user.has_perm("core.change_request"),
        "settings": user.has_perm("core.change_team"),
        "add_type": user.has_perm("core.add_intakepath"),
        "edit_type": user.has_perms(("core.change_intakepath", "core.add_intaketemplate")),
        "edit_zone": user.has_perms(("core.change_zone", "core.add_intaketemplate")),
        "assign": user.has_perms(("core.add_dutyrosterentry", "core.change_dutyrosterentry")),
        "sync": user.has_perms((
            "core.change_dutyrosterentry", "core.delete_dutyrosterentry", "core.add_dutymember",
        )),
    }


class AccessForm(forms.Form):
    user = forms.ModelChoiceField(queryset=get_user_model().objects.none(), required=False, label=_lazy("Employee"))
    group = forms.ModelChoiceField(queryset=Group.objects.none(), required=False, label=_lazy("Access group"))

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = get_user_model().objects.filter(  # type: ignore[attr-defined]
            is_staff=True, is_active=True, is_superuser=False,
        ).order_by("username")
        self.fields["group"].queryset = Group.objects.order_by("name")  # type: ignore[attr-defined]


def _context(request: HttpRequest, title: str, **extra: Any) -> dict[str, Any]:
    return {**admin.site.each_context(request), "title": title, **extra}


def _require_superuser(request: HttpRequest) -> None:
    if not request.user.is_active or not request.user.is_superuser:
        raise PermissionDenied


def _selected_team(request: HttpRequest, *, source: Any = None) -> Team | None:
    teams = scoped_teams(request.user)
    raw_id = (source if source is not None else request.GET).get("team")
    if raw_id:
        # A forged/removed grant fails closed instead of selecting another team.
        return get_object_or_404(teams, pk=positive_id(raw_id))
    return teams.first()


@require_http_methods(["GET", "POST"])
def teams_view(request: HttpRequest) -> HttpResponse:
    model_admin = admin.site._registry[Team]
    if not model_admin.has_view_permission(request):
        raise PermissionDenied
    team = _selected_team(request)
    creating = request.GET.get("new") == "1"
    timing_example = None
    if request.method == "POST":
        if request.POST.get("action") not in {"save", "preview"}:
            return HttpResponseBadRequest(_("Unknown action."))
        team = _selected_team(request, source=request.POST) if request.POST.get("team") else None
        creating = team is None
        allowed = (
            model_admin.has_add_permission(request) if creating else model_admin.has_change_permission(request, team)
        )
        if not allowed:
            raise PermissionDenied
        form = TeamForm(request.POST, instance=team)
        if form.is_valid():
            if request.POST.get("action") == "preview":
                try:
                    start_text = form.cleaned_data.get("preview_start")
                    start = datetime.fromisoformat(start_text) if start_text else timezone.now()
                    timing_example = team_timing_example(
                        form.instance, start, form.cleaned_data.get("preview_urgency") or "normal",
                    )
                except (ValueError, OverflowError):
                    form.add_error(None, _("Check the example date, working hours and positive SLA hours."))
            else:
                return _save_team_form(request, form, creating, model_admin)
    else:
        if creating:
            if not model_admin.has_add_permission(request):
                raise PermissionDenied
            team = None
        form = TeamForm(instance=team)
    teams = scoped_teams(request.user)
    creating = team is None and model_admin.has_add_permission(request)
    can_change = (
        model_admin.has_add_permission(request) if team is None else model_admin.has_change_permission(request, team)
    )
    if not can_change:
        for field in form.fields.values():
            field.disabled = True
    return TemplateResponse(request, "admin/teams/teams.html", _context(
        request, _("New team") if creating else _("Teams"), teams=teams, team=team, form=form, creating=creating,
        can_change=can_change, can_add=model_admin.has_add_permission(request),
        form_sections=_form_sections(form), timing_example=timing_example,
        command_prefix=get_trigger_prefix(form.instance),
        inherited_command_prefix=get_trigger_prefix(None),
    ))


def _save_team_form(request: HttpRequest, form: TeamForm, creating: bool, model_admin: Any) -> HttpResponse:
    """Save only after an explicit save action; preview never reaches this path."""
    with transaction.atomic():
        saved = form.save(commit=False)
        if creating:
            saved.created_by = "django-admin"
        saved.save()
        if creating:
            model_admin.log_addition(request, saved, _("Team created"))
        else:
            model_admin.log_change(request, saved, _("Team settings updated"))
    messages.success(request, _("Team saved."))
    if not creating and request.GET.get("from_duty") == "1":
        return redirect(f"{reverse('admin:duty_page')}?team={saved.pk}#source-sheet")
    return redirect(f"{reverse('admin:teams')}?team={saved.pk}")


def _inspect_access(team: Team, raw_id: str) -> dict[str, Any]:
    employee = get_object_or_404(get_user_model(), pk=positive_id(raw_id))
    direct = TeamMembership.objects.filter(team=team, user=employee).exists()
    groups = list(TeamGroupMembership.objects.filter(
        team=team, group__user=employee,
    ).order_by("group__name").values_list("group__name", flat=True))
    can_enter = employee.is_active and employee.is_staff
    in_scope = bool(direct or groups or employee.is_superuser)
    permissions = {
        action: can_enter and in_scope and allowed for action, allowed in setup_permissions(employee).items()
    }
    actions = {
        "requests": _("View requests"),
        "settings": _("Change team settings"),
        "add_type": _("Create request types"),
        "edit_type": _("Change the action for a request type"),
        "edit_zone": _("Change the action for a topic"),
        "assign": _("Assign duty officers"),
        "sync": _("Sync the duty schedule"),
    }
    return {
        "employee": employee, "direct": direct, "groups": groups, "can_enter": can_enter,
        "in_scope": in_scope, "permissions": permissions,
        "actions": [(title, permissions[key]) for key, title in actions.items()],
    }


def _access_url(team: Team, kind: str, target_id: int) -> str:
    url = f"{reverse('admin:team_access')}?team={team.pk}"
    if kind == "user":
        url += f"&inspect_user={target_id}#access-result"
    return url


@require_http_methods(["GET", "POST"])
def team_access_view(request: HttpRequest) -> HttpResponse:
    _require_superuser(request)
    team = _selected_team(request, source=request.POST if request.method == "POST" else None)
    form = AccessForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        action = request.POST.get("action", "")
        if team is None or not request.POST.get("team"):
            return HttpResponseBadRequest(_("Select a team."))
        if action not in {"grant_user", "grant_group", "revoke_user", "revoke_group"}:
            return HttpResponseBadRequest(_("Unknown action."))
        kind = action.split("_")[1]
        if action.startswith("revoke_"):
            # Revocation also works for disabled users no longer offered by the picker.
            model = TeamMembership if kind == "user" else TeamGroupMembership
            target_id = positive_id(request.POST.get(kind))
            if target_id is None:
                return HttpResponseBadRequest(_("Select an employee or a group."))
            with transaction.atomic():
                deleted, _details = model.objects.filter(team=team, **{f"{kind}_id": target_id}).delete()
                if deleted:
                    admin.site._registry[Team].log_change(
                        request, team,
                        _("Team access revoked: %(kind)s %(id)s") % {"kind": kind, "id": target_id},
                    )
            if deleted:
                return redirect(_access_url(team, kind, target_id))
            return redirect(f"{reverse('admin:team_access')}?team={team.pk}")
        if form.is_valid():
            target = form.cleaned_data[kind]
            if target is None:
                form.add_error(kind, _("Select an employee or a group."))
            else:
                model = TeamMembership if kind == "user" else TeamGroupMembership
                with transaction.atomic():
                    _grant, created = model.objects.get_or_create(team=team, **{kind: target})
                    if created:
                        admin.site._registry[Team].log_change(
                            request, team,
                            _("Team access granted: %(kind)s %(id)s") % {"kind": kind, "id": target.pk},
                        )
                messages.success(request, _(
                    "Team access granted. The employee’s section permissions still apply."
                ))
                return redirect(_access_url(team, kind, target.pk))
    raw_id = request.GET.get("inspect_user")
    return TemplateResponse(request, "admin/teams/access.html", _context(
        request, _("Team access"), teams=scoped_teams(request.user), team=team, form=form,
        inspection=_inspect_access(team, raw_id) if team and raw_id else None,
        employees=get_user_model().objects.order_by("username").only("username", "first_name", "last_name"),
        memberships=TeamMembership.objects.filter(team=team).select_related("user"),
        group_memberships=TeamGroupMembership.objects.filter(team=team).select_related("group").prefetch_related("group__user_set"),
    ))


@require_http_methods(["GET", "POST"])
def team_delete_view(request: HttpRequest, team_id: int) -> HttpResponse:
    _require_superuser(request)
    team = get_object_or_404(Team, pk=team_id)
    expected = {"team": team.pk, "name": team.trigger, "user": request.user.pk}
    error = ""
    status = 200
    if request.method == "POST":
        try:
            payload = signing.loads(request.POST.get("confirmation_token", ""), salt=_DELETE_SALT, max_age=900)
        except signing.BadSignature:
            payload = None
        if (
            payload != expected or request.POST.get("confirm_name") != team.trigger
            or request.POST.get("confirm") != "yes"
        ):
            error, status = _("Confirm deletion: enter the exact team name and check the confirmation box."), 400
        else:
            try:
                with transaction.atomic():
                    # The parent lock also blocks new request FK inserts until commit.
                    team = get_object_or_404(Team.objects.select_for_update(), pk=team_id)
                    statuses = list(
                        Request.objects.select_for_update().filter(team=team).values_list("status", flat=True)
                    )
                    if team.trigger != payload["name"]:
                        error, status = _("The team name changed. Confirm again."), 409
                    elif any(value != RequestStatus.CLOSED for value in statuses):
                        error = _("Close all requests first, including answered requests. Deletion is blocked.")
                        status = 409
                    else:
                        # Request.team stays PROTECT for every generic deletion path.
                        Request.objects.filter(team=team).delete()
                        admin.site._registry[Team].log_deletions(request, Team.objects.filter(pk=team.pk))
                        team.delete()
            except ProtectedError:
                error, status = _("Protected related data exists. The team was not deleted."), 409
            if not error:
                messages.success(request, _("The team and its closed history have been permanently deleted."))
                return redirect("admin:teams")
    return TemplateResponse(request, "admin/teams/delete.html", _context(
        request, _("Permanently delete team"), team=team, error=error,
        closed_count=team.requests.filter(status=RequestStatus.CLOSED).count(),
        active_count=team.requests.exclude(status=RequestStatus.CLOSED).count(),
        confirmation_token=signing.dumps(expected, salt=_DELETE_SALT),
    ), status=status)
