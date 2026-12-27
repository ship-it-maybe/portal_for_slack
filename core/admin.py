"""Admin forms, permissions and edit views for the request workflow."""

import csv
import json
from typing import TYPE_CHECKING, Any, cast

from django import forms
from django.contrib import admin
from django.contrib.admin.exceptions import NotRegistered
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import GroupAdmin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.db.models import Q, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.html import escape, format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _

from core.services.intake import (
    MAX_MODAL_TITLE_LENGTH,
    MAX_OPTION_TEXT_LENGTH,
    MAX_TEMPLATE_TEXT_LENGTH,
)
from core.services.slack_text import csv_safe
from core.services.team_integrity import check_team
from core.team_management import TeamRoutingForm

from core.models import (
    BotSettings,
    DutyCalendar,
    DutyMember,
    DutyRosterEntry,
    IntakeOutcomeLog,
    IntakePath,
    IntakeTemplate,
    MirrorEvent,
    ProcessedEvent,
    Request,
    RequestEpisode,
    RequestStatus,
    Team,
    TeamAdmin,
    TeamGroupMembership,
    TeamMembership,
    Zone,
)

admin.site.site_header = "Portal"
admin.site.site_title = "Portal for Slack"
admin.site.index_title = ""


User = get_user_model()


class EmailAdminAuthenticationForm(AdminAuthenticationForm):

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["username"].label = _("Email")


class EmailUserCreationForm(UserCreationForm):

    class Meta(UserCreationForm.Meta):  # type: ignore[name-defined]
        model = User
        fields = ("email",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["email"].required = True

    def clean_email(self) -> str:
        email = (self.cleaned_data.get("email") or "").strip()
        if not email:
            raise forms.ValidationError(_("Enter an email address."))
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(_("An employee with this email address already exists."))
        return email

    def save(self, commit: bool = True) -> Any:
        user = super().save(commit=False)
        email = self.cleaned_data["email"]
        user.email = email
        user.username = email
        if commit:
            user.save()
        return user


class EmailUserAdmin(DjangoUserAdmin):
    add_form = EmailUserCreationForm
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("email", "password1", "password2")}),
    )
    list_display = ("email", "is_staff", "is_superuser", "is_active")
    ordering = ("email",)
    search_fields = ("email", "username", "first_name", "last_name")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return request.user.is_superuser

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        # Group membership now carries team access, so account edits delegate scope.
        return request.user.is_superuser

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return request.user.is_superuser

    # "Users and groups" is account/permission administration, not team
    # operations — hidden from the sidebar for non-superusers the same way
    # as the rest of the auth surface (TeamMembership/BotSettings —
    # has_module_permission), not get_model_perms: this is a stock Django
    # section; reads still respect auth.view_user, writes require superuser.
    def has_module_permission(self, request: HttpRequest) -> bool:
        return request.user.is_superuser


try:
    admin.site.unregister(User)
except NotRegistered:
    pass
admin.site.register(User, EmailUserAdmin)
admin.site.login_form = EmailAdminAuthenticationForm


# Same scope as User above — "Groups" (django auth) is not an operational
# section for a team lead, superuser only.
#
# The default `permissions` widget lists every Permission across ALL Django
# models (contenttype/session/permission/logentry — housekeeping models with
# no operational meaning for our groups), plus add/change/delete on
# auth.User, which groups don't grant (accounts are created by superusers
# only, see `EmailUserAdmin.has_module_permission` above). Narrow the
# queryset to permissions on our own models (app "core") plus one utility
# exception — "can view users" (auth.user, view) — so a team lead can see
# who's in the system without being able to change them.
class _SuperuserOnlyGroupAdmin(GroupAdmin):
    def has_module_permission(self, request: HttpRequest) -> bool:
        return request.user.is_superuser

    def has_view_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return request.user.is_superuser

    def has_add_permission(self, request: HttpRequest) -> bool:
        return request.user.is_superuser

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return request.user.is_superuser

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return request.user.is_superuser

    def formfield_for_manytomany(
        self, db_field: Any, request: HttpRequest, **kwargs: Any
    ) -> Any:
        if db_field.name == "permissions":
            qs: QuerySet[Permission] = Permission.objects.filter(
                Q(content_type__app_label="core")
                | Q(
                    content_type__app_label="auth",
                    content_type__model="user",
                    codename="view_user",
                )
            ).select_related("content_type")
            kwargs["queryset"] = qs
            formfield = super().formfield_for_manytomany(db_field, request, **kwargs)
            if formfield is not None:
                formfield.help_text = _(

                        "Available permissions cover bot sections and viewing employee accounts. System "
                        "permissions are hidden."
                )
            return formfield
        return super().formfield_for_manytomany(db_field, request, **kwargs)


try:
    admin.site.unregister(Group)
except NotRegistered:
    pass
admin.site.register(Group, _SuperuserOnlyGroupAdmin)


def _user_team_ids(user: Any) -> list[int]:
    from core.services.analytics import user_team_ids

    return user_team_ids(user)


def _disable_related_widget_icons(formfield):
    """Remove shortcuts that bypass the team editor."""
    if formfield is None:
        return formfield
    widget = formfield.widget
    if hasattr(widget, "can_add_related"):
        widget.can_add_related = False
        widget.can_change_related = False
        widget.can_delete_related = False
        widget.can_view_related = False
    return formfield


if TYPE_CHECKING:
    _IntegrityBannerBase = admin.ModelAdmin
else:
    _IntegrityBannerBase = object


class IntegrityBannerMixin(_IntegrityBannerBase):
    """Show configuration issues for the selected team."""

    def changelist_view(self, request: HttpRequest, extra_context: dict[str, Any] | None = None) -> HttpResponse:
        team_ids = (
            self.get_queryset(request)
            .order_by()
            .values_list("team_id", flat=True)
            .distinct()
        )
        errors: list[str] = []
        for team in Team.objects.filter(id__in=list(team_ids)[:50]):
            for issue in check_team(team):
                if issue.level == "error":
                    errors.append(f"{team}: {issue.message}")
        if errors:
            from django.contrib import messages

            preview = errors[:5]
            text = _("Configuration integrity — errors found: ") + " | ".join(preview)
            if len(errors) > len(preview):
                text += _(" …and %(count)d more.") % {"count": len(errors) - len(preview)}
            messages.warning(request, text)
        return super().changelist_view(request, extra_context)


class _ScopedRelationFilter(admin.RelatedFieldListFilter):
    """Django normally builds filter options from all related rows, even for scoped lists."""

    def field_choices(self, field, request, model_admin):
        lookup = "pk__in" if field.related_model is Team else "team_id__in"
        return field.get_choices(
            include_blank=False, limit_choices_to={lookup: _user_team_ids(request.user)},
            ordering=self.field_admin_ordering(field, request, model_admin),
        )


class TeamScopedAdmin(admin.ModelAdmin):
    """Limit rows and relationship choices to teams the user can manage."""

    team_lookup = "team"

    def get_list_filter(self, request):
        filters = super().get_list_filter(request)
        if request.user.is_superuser:
            return filters
        return [
            (key, _ScopedRelationFilter) if key in ("team", "zone", "intake_path") else key
            for key in filters
        ]

    def _scope_filter(self, request):
        ids = _user_team_ids(request.user)
        if self.team_lookup == "":
            return {"id__in": ids}
        return {f"{self.team_lookup}__in": ids}

    def _obj_team_id(self, obj):
        if self.team_lookup == "":
            return obj.pk
        return getattr(obj, f"{self.team_lookup}_id", None)

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        return qs.filter(**self._scope_filter(request))

    def _owns(self, request, obj):
        if obj is None:
            return True
        team_id = self._obj_team_id(obj)
        return team_id in set(_user_team_ids(request.user))

    def has_view_permission(self, request, obj=None):
        if request.user.is_superuser:
            return True
        if not super().has_view_permission(request, obj):
            return False
        return self._owns(request, obj)

    def has_change_permission(self, request, obj=None):
        if request.user.is_superuser:
            return True
        if not super().has_change_permission(request, obj):
            return False
        return self._owns(request, obj)

    def has_delete_permission(self, request, obj=None):
        if request.user.is_superuser:
            return True
        if not super().has_delete_permission(request, obj):
            return False
        return self._owns(request, obj)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "team" and not request.user.is_superuser:
            kwargs["queryset"] = Team.objects.filter(
                id__in=_user_team_ids(request.user)
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        if self.team_lookup == "team" and not initial.get("team") and not request.user.is_superuser:
            team_ids = list(_user_team_ids(request.user))
            if len(team_ids) == 1:
                initial["team"] = str(team_ids[0])
        return initial


_TREE_RETURN_FLAG = "return_to_tree"
_TREE_RETURN_TEAM = "tree_team"
_TREE_RETURN_ANCHOR = "tree_anchor"


if TYPE_CHECKING:
    _TreeBuilderReturnBase = admin.ModelAdmin
else:
    _TreeBuilderReturnBase = object


class TreeBuilderReturnMixin(_TreeBuilderReturnBase):
    """Return to the same branch of the routing tree after an edit."""

    def _tree_builder_anchor(self, obj: Any) -> str:
        if isinstance(obj, IntakePath):
            return f"path-{obj.pk}"
        if isinstance(obj, Zone):
            return f"zone-{obj.pk}"
        if isinstance(obj, IntakeTemplate):
            return f"template-{obj.pk}"
        return ""

    def _tree_builder_redirect_url(self, request: HttpRequest, obj: Any) -> str:
        if request.GET.get(_TREE_RETURN_FLAG) != "1":
            return ""
        team_id = request.GET.get(_TREE_RETURN_TEAM) or ""
        if not team_id and hasattr(self, "_obj_team_id"):
            resolved = getattr(self, "_obj_team_id")(obj)
            team_id = str(resolved or "")
        if not team_id:
            return ""
        anchor = request.GET.get(_TREE_RETURN_ANCHOR) or self._tree_builder_anchor(obj)
        url = reverse("admin:intake_tree") + f"?team={team_id}"
        if anchor:
            url += f"#{anchor}"
        return url

    def _tree_builder_response(self, request: HttpRequest, obj: Any) -> HttpResponse | None:
        if "_save" not in request.POST:
            return None
        url = self._tree_builder_redirect_url(request, obj)
        if not url:
            return None
        return HttpResponseRedirect(url)

    def _plain_save_continue_response(self, request: HttpRequest, obj: Any) -> HttpResponse | None:
        """Preserve the current edit page when the user chooses to continue."""
        if "_save" not in request.POST:
            return None
        opts = obj._meta
        return HttpResponseRedirect(
            reverse(f"admin:{opts.app_label}_{opts.model_name}_change", args=(obj.pk,))
        )

    def response_add(self, request: HttpRequest, obj: Any, post_url_continue: str | None = None) -> HttpResponse:
        response = super().response_add(request, obj, post_url_continue)
        return (
            self._tree_builder_response(request, obj)
            or self._plain_save_continue_response(request, obj)
            or response
        )

    def response_change(self, request: HttpRequest, obj: Any) -> HttpResponse:
        response = super().response_change(request, obj)
        return (
            self._tree_builder_response(request, obj)
            or self._plain_save_continue_response(request, obj)
            or response
        )


class ZoneInline(admin.TabularInline):
    model = Zone
    extra = 0
    # `intake_path` (level 1) is added here — a short select fits naturally
    # in a tabular inline. Detailed outcome configuration (outcome_type/
    # target_channel_id/duty_role/template) lives on the separate Zone page
    # (`ZoneModelAdmin` below), not here: keeps the existing inline from
    # growing extra columns — deliberately not building a custom drag&drop
    # tree UI.
    fields = ("name", "description", "intake_path", "duty_calendar", "sort_order", "is_active")
    verbose_name_plural = _(
        "Topics (configure bot actions on the «Request routing» page)"
    )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        team_id = request.resolver_match.kwargs.get("object_id")
        if db_field.name == "duty_calendar":
            if team_id is not None:
                kwargs["queryset"] = DutyCalendar.objects.filter(team_id=team_id)
            else:
                kwargs["queryset"] = DutyCalendar.objects.none()
        elif db_field.name == "intake_path":
            if team_id is not None:
                kwargs["queryset"] = IntakePath.objects.filter(team_id=team_id)
            else:
                kwargs["queryset"] = IntakePath.objects.none()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
        # 208 add/change/delete/view icons on the team card (52 rows × 4
        # icons for these two FK fields) — strip them entirely. The call
        # site matters — see the `_disable_related_widget_icons` docstring.
        if db_field.name in ("duty_calendar", "intake_path"):
            formfield = _disable_related_widget_icons(formfield)
        return formfield


class IntakePathInline(admin.TabularInline):
    model = IntakePath
    extra = 0
    fields = ("name", "description", "is_urgent_flow", "sort_order", "is_active")


class TeamAdminInline(admin.TabularInline):
    model = TeamAdmin
    extra = 0
    fields = ("slack_user_id",)
    verbose_name = _("Team admin")
    verbose_name_plural = _("Team admins")


class DutyCalendarAdminForm(forms.ModelForm):
    class Meta:
        model = DutyCalendar
        fields = "__all__"

    def clean(self):
        cleaned = super().clean() or {}
        team = cleaned.get("team")
        is_default = cleaned.get("is_default")
        if team and is_default:
            others = DutyCalendar.objects.filter(team=team, is_default=True)
            if self.instance.pk:
                others = others.exclude(pk=self.instance.pk)
            if others.exists():
                self.add_error(
                    "is_default",
                    _(
                        "The team already has a default calendar. Uncheck it there "
                        "or here."
                    ),
                )
        return cleaned


class DutyCalendarInline(admin.TabularInline):
    model = DutyCalendar
    form = DutyCalendarAdminForm
    extra = 0
    fields = ("name", "calendar_id", "is_default", "is_active")


_CHANNEL_ID_HINT = _(

        "Enter the team channel Slack ID, for example C0123ABCDEF, not its URL. Copy the ID at the bottom of "
        "the channel details in Slack."
)


@admin.register(Team)
class TeamModelAdmin(TeamScopedAdmin):
    form = TeamRoutingForm
    team_lookup = ""
    change_form_template = "admin/core/team/change_form.html"
    list_display = (
        "trigger",
        "internal_channel_id",
        "duty_tz",
        "is_active",
        "updated_at",
    )
    search_fields = ("trigger", "internal_channel_id")
    list_filter = ("is_active",)
    sortable_by = ("trigger", "is_active", "updated_at")
    readonly_fields = ("created_by", "created_at", "updated_at")
    inlines = [IntakePathInline, ZoneInline, TeamAdminInline, DutyCalendarInline]
    fieldsets = (
        (None, {
            "fields": (
                "trigger",
                "internal_channel_id",
                "is_active",
            ),
            "description": _CHANNEL_ID_HINT,
        }),
        (_("Duty (Google Calendar)"), {
            "fields": ("duty_tz",),
            "description": _(
                "Duty calendars are configured below (the «Duty: Google calendars "
                "(fallback)» section): calendar ID and the «Default» flag. Google "
                "Calendar API access is set "
                "globally via the environment variables "
                "<code>GOOGLE_CLIENT_ID</code>, <code>GOOGLE_CLIENT_SECRET</code>, "
                "<code>GOOGLE_REFRESH_TOKEN</code> (an OAuth refresh token of an account "
                "that has «See all event details» access to these calendars). "
                "Without them the duty officer will not be filled in, even if calendars are set here. "
                "Event format: summary — the role name, description — the Slack user ID "
                "(U.../&lt;@U...&gt;) or an email. Diagnostics: "
                "<code>python manage.py gcal_probe --trigger X</code>."
            ),
        }),
        # Sheets supports published CSV and private tables through Calendar OAuth.
        (_("Duty (Google Sheets)"), {
            "fields": ("duty_sheet_url",),
            "description": _(
                "Published CSV link or private Google Sheets link. Private sheets require access for the "
                "connected Google account. Synced hourly."
            ),
        }),
        (_("Team settings"), {
            "fields": (
                "trigger_prefix",
                "language",
                "sla_normal_hours",
                "sla_urgent_hours",
                "work_day_start",
                "work_day_end",
                "skip_weekends",
                "auto_close_hours",
                "auto_close_clarify_hours",
                "auto_close_unanswered",
                "rate_limit_per_user_per_min",
            ),
            "classes": ("collapse",),
            "description": _(
                "Empty — the global value from «Global settings» is used. "
                "Data retention, the Google Calendar timeout and the «department» field "
                "are global only and are not overridden here."
            ),
        }),
        (_("System"), {
            "fields": ("created_by", "created_at", "updated_at"),
            "classes": ("collapse",),
        }),
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if field is not None:
            if db_field.name == "skip_weekends":
                field.widget.choices = (("unknown", _("Inherit")), ("true", _("Yes")), ("false", _("No")))
            elif db_field.name == "language" and isinstance(field, forms.ChoiceField):
                field.choices = [("", _("Inherit")), *[(value, label) for value, label in db_field.choices if value]]
        return field

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if obj is not None:
            return fieldsets
        # On the add form "System" would show only empty readonly fields
        # (created_by/created_at/updated_at don't exist yet) — looks like a
        # required-fields error to a newcomer. Hide the group entirely until
        # the object is created; it returns on the change form.
        return tuple(fs for fs in fieldsets if fs[0] != _("System"))

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        # Closed history can only be removed through the explicit team confirmation flow.
        return request.user.is_superuser

    def change_view(self, request, object_id, form_url="", extra_context=None):
        extra_context = extra_context or {}
        try:
            team = self.get_object(request, object_id)
        except Exception:
            team = None
        if team is not None:
            extra_context["integrity_issues"] = check_team(team)
        return super().change_view(request, object_id, form_url, extra_context)

    def save_model(self, request, obj, form, change):
        if not change and not obj.created_by:
            obj.created_by = "django-admin"
        super().save_model(request, obj, form, change)

    def response_change(self, request, obj):
        response = super().response_change(request, obj)
        if request.GET.get("from_duty") == "1" and "_save" in request.POST:
            return HttpResponseRedirect(f"{reverse('admin:duty_page')}?team={obj.pk}#source-gcal")
        if request.GET.get("return_to_team") == "1":
            if "_save" in request.POST:
                return HttpResponseRedirect(f"{reverse('admin:teams')}?team={obj.pk}")
            if "_continue" in request.POST:
                return HttpResponseRedirect(
                    f"{reverse('admin:core_team_change', args=[obj.pk])}?return_to_team=1"
                )
        return response


# duty_role is a free-form SlugField without a picklist, so it's easy to
# typo and end up with a zone whose DUTY_PING never finds a duty officer
# (the role won't match any roster row). `<datalist>` is the cheapest hint
# (native HTML, no JS frameworks, same trick as the channel picker above):
# the field stays free-form, but the browser offers autocomplete from the
# team's actually-used roles.
_DUTY_ROLE_DATALIST_ID = "zone-duty-role-list"


def _duty_role_datalist_html(request: HttpRequest, obj: Zone | None) -> str:
    if obj is not None:
        team_ids: list[int] | None = [obj.team_id]
    elif request.user.is_superuser:
        team_ids = None
    else:
        team_ids = list(_user_team_ids(request.user))

    qs = DutyRosterEntry.objects.order_by().values_list("role", flat=True).distinct()
    if team_ids is not None:
        qs = qs.filter(team_id__in=team_ids)
    roles = sorted(set(qs))
    options = "".join(f'<option value="{escape(r)}">' for r in roles)
    return f'<datalist id="{_DUTY_ROLE_DATALIST_ID}">{options}</datalist>'


_OUTCOME_VISIBILITY_CONTROLLED_FIELDS = ("target_channel_id", "duty_role", "template")


def _build_outcome_visibility_script() -> str:
    return (
        "<script>(function(){"
        "var FIELDS_BY_OUTCOME={"
        "'mirror':['duty_role'],"
        "'stub_link':['target_channel_id','template'],"
        "'duty_ping':['duty_role','template'],"
        "'suggest':['template']"
        "};"
        "var CONTROLLED=['target_channel_id','duty_role','template'];"
        "document.addEventListener('DOMContentLoaded',function(){"
        "var select=document.getElementById('id_outcome_type');"
        "if(!select)return;"
        "function apply(){"
        "var shown=FIELDS_BY_OUTCOME[select.value]||[];"
        "CONTROLLED.forEach(function(name){"
        "var input=document.getElementById('id_'+name);"
        "if(!input)return;"
        "var row=input.closest('.form-row')||input.parentElement;"
        "if(row){row.style.display=shown.indexOf(name)===-1?'none':'';}"
        "});"
        "}"
        "select.addEventListener('change',apply);"
        "apply();"
        "});"
        "})();</script>"
    )


def _append_slack_limit_help_text(field: forms.Field, limit: int) -> None:
    note = _("Max %(limit)d characters (Slack limit).") % {"limit": limit}
    field.help_text = f"{field.help_text} {note}" if field.help_text else note


def _build_char_counter_script(limits: dict[str, int]) -> str:
    limits_json = json.dumps(limits)
    return (
        "<script>(function(){"
        f"var LIMITS={limits_json};"
        "document.addEventListener('DOMContentLoaded',function(){"
        "Object.keys(LIMITS).forEach(function(name){"
        "var el=document.getElementById('id_'+name);"
        "if(!el)return;"
        "var limit=LIMITS[name];"
        "var counter=document.createElement('div');"
        "counter.className='scb-char-counter';"
        "counter.style.fontSize='11px';"
        "counter.style.marginTop='2px';"
        "el.insertAdjacentElement('afterend',counter);"
        "function update(){"
        "var len=el.value.length;"
        "counter.textContent=len+'/'+limit;"
        "counter.style.color=len>limit?'#ba2121':'#666';"
        "}"
        "el.addEventListener('input',update);"
        "update();"
        "});"
        "});"
        "})();</script>"
    )


class ZoneAdminForm(forms.ModelForm):
    """«Department without intake_path» bug: for a department
    (`parent` set), `intake_path` is an invariant inherited from the parent
    (`Zone.clean`, core/models.py:499-508), and it's hidden in the form (see
    `ZoneModelAdmin.get_fieldsets`). A field excluded from fieldsets is not
    part of the `ModelForm.Meta.fields` that `ModelAdmin.get_form` builds —
    so `construct_instance()` doesn't touch it, and `self.instance` reaches
    `Zone.full_clean()` (called by Django in `_post_clean()`, BEFORE
    `ZoneModelAdmin.save_model`) with whatever intake path was set when the
    form was opened. If that's empty/out of sync (legacy data or a manual
    edit predating this fix), validation fails before `save_model` gets a
    chance to fill it in. Hence setting it here, in `clean()`, which runs
    before `_post_clean()`.
    """

    class Meta:
        model = Zone
        fields = "__all__"

    def clean(self):
        cleaned = super().clean() or {}
        if self.instance.parent_id is not None:
            self.instance.intake_path_id = self.instance.parent.intake_path_id
        return cleaned


@admin.register(Zone)
class ZoneModelAdmin(TreeBuilderReturnMixin, IntegrityBannerMixin, TeamScopedAdmin):
    """Hidden from the sidebar/app_index (menu diet) — see docstring of
    `IntakePathModelAdmin` above. Direct URL and full editing
    (`target_channel_id`, `is_urgent_flow` via the path, deletion) remain
    available via the «Full edit →» link from the tree."""

    def get_model_perms(self, request: HttpRequest) -> dict[str, bool]:
        return {}

    form = ZoneAdminForm
    team_lookup = "team"
    readonly_fields = ("parent",)
    list_display = (
        "team",
        "name",
        "description",
        "intake_path",
        "duty_calendar",
        "outcome_type",
        "sort_order",
        "is_active",
    )
    list_filter = ("team", "is_active", "outcome_type", "intake_path")
    search_fields = ("name", "description")
    ordering = ("team", "sort_order", "name")
    sortable_by = ("name", "sort_order", "is_active")
    fieldsets = (
        (None, {
            "fields": ("team", "name", "description", "intake_path", "sort_order", "is_active"),
        }),
        (_("Duty officer"), {
            "fields": ("duty_role", "duty_calendar"),
            "description": _(
                "The bot checks the schedule for the selected role and date first, then uses the fallback "
                "calendar."),
        }),
        (_("Bot action"), {
            "fields": ("outcome_type", "target_channel_id", "template"),
            "description": _("Configure the fields for the selected bot action."),
        }),
    )

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        hint_html = _duty_role_datalist_html(request, obj)
        script_html = _build_outcome_visibility_script()
        # Live «X/N» counter under name/description — the same limit
        # (`MAX_OPTION_TEXT_LENGTH`) as `Zone.clean()`.
        counter_html = _build_char_counter_script(
            {"name": MAX_OPTION_TEXT_LENGTH, "description": MAX_OPTION_TEXT_LENGTH}
        )
        updated = []
        for name, opts in fieldsets:
            if name is None:
                fields = opts["fields"]
                # «Department without intake_path» bug: for a department
                # (parent set), `intake_path` is an inherited invariant, not
                # a free-form field (see ZoneAdminForm.clean, Zone.clean).
                # Hide it the same way as duty_calendar below, and show the
                # parent's read-only value in its place so the inheritance
                # is visible.
                if obj is not None and obj.parent_id is not None:
                    fields = tuple(
                        "parent" if f == "intake_path" else f for f in fields
                    )
                opts = {
                    **opts,
                    "fields": fields,
                    "description": mark_safe(str(opts.get("description", "")) + counter_html),
                }
            elif name == _("Duty officer"):
                fields = opts["fields"]
                # For a department (parent set), the `duty_calendar` field
                # (legacy GCal fallback) is hidden — a department routes the
                # duty officer only by its roster role (`duty_role`); the
                # calendar is a domain property, not a department one.
                # Domains (parent empty) keep the field visible, as before.
                if obj is not None and obj.parent_id is not None:
                    fields = tuple(f for f in fields if f != "duty_calendar")
                opts = {
                    **opts,
                    "fields": fields,
                    "description": mark_safe(str(opts["description"]) + hint_html),
                }
            elif name == _("Bot action"):
                opts = {**opts, "description": mark_safe(str(opts["description"]) + script_html)}
            updated.append((name, opts))
        return tuple(updated)

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == "duty_role" and field is not None:
            field.widget.attrs["list"] = _DUTY_ROLE_DATALIST_ID
        elif db_field.name in ("name", "description") and field is not None:
            _append_slack_limit_help_text(field, MAX_OPTION_TEXT_LENGTH)
        return field

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        zone_id = request.resolver_match.kwargs.get("object_id")
        zone = Zone.objects.filter(pk=zone_id).first() if zone_id else None
        if db_field.name == "duty_calendar":
            if zone is not None:
                kwargs["queryset"] = DutyCalendar.objects.filter(team_id=zone.team_id)
            elif not request.user.is_superuser:
                kwargs["queryset"] = DutyCalendar.objects.filter(
                    team_id__in=_user_team_ids(request.user)
                )
        elif db_field.name == "intake_path":
            if zone is not None:
                kwargs["queryset"] = IntakePath.objects.filter(team_id=zone.team_id)
            elif not request.user.is_superuser:
                kwargs["queryset"] = IntakePath.objects.filter(
                    team_id__in=_user_team_ids(request.user)
                )
        elif db_field.name == "template":
            if zone is not None:
                kwargs["queryset"] = IntakeTemplate.objects.filter(team_id=zone.team_id)
            elif not request.user.is_superuser:
                kwargs["queryset"] = IntakeTemplate.objects.filter(
                    team_id__in=_user_team_ids(request.user)
                )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(TeamAdmin)
class TeamAdminModelAdmin(TeamScopedAdmin):
    team_lookup = "team"
    list_display = ("team", "slack_user_id", "created_at")
    list_filter = ("team",)
    search_fields = ("slack_user_id",)
    sortable_by = ("created_at",)


@admin.action(description=_("Export to CSV"))
def export_requests_csv(modeladmin, request, queryset):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="support_comms_requests.csv"'
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";")
    writer.writerow([
        "id",
        "team",
        "route_label",
        "urgency",
        "status",
        "author_user_id",
        "author_name",
        "author_department",
        "duty_user_id",
        "answered_by_user_id",
        "first_response_seconds",
        "question_text",
        "created_at",
        "answered_at",
        "closed_at",
        "last_activity_at",
        "sla_deadline",
        "sla_breach_notified_at",
        "routed_calendar",
        "resolution_workflow", "assignee_user_id", "work_period", "resolved_at",
        "resolved_by_user_id", "resolution_ts", "cancellation_reason",
        "resolution_count", "resolution_seconds", "historical_sla_breach",
    ])
    from core.services.analytics import reporting_queryset

    for r in reporting_queryset(queryset).select_related("team", "zone", "intake_path", "routed_calendar"):
        writer.writerow([
            r.id,
            csv_safe(r.team.trigger if r.team_id else ""),
            csv_safe(r.zone.name if r.zone else (r.intake_path.name if r.intake_path else "")),
            r.urgency,
            r.status,
            r.author_user_id,
            csv_safe(r.author_name),
            csv_safe(r.author_department),
            r.duty_user_id,
            r.answered_by_user_id,
            r.first_response_seconds if r.first_response_seconds is not None else "",
            csv_safe((r.question_text or "").replace("\n", " ").replace("\r", " ")),
            r.created_at.isoformat() if r.created_at else "",
            r.answered_at.isoformat() if r.answered_at else "",
            r.closed_at.isoformat() if r.closed_at else "",
            r.last_activity_at.isoformat() if r.last_activity_at else "",
            r.sla_deadline.isoformat() if r.sla_deadline else "",
            r.sla_breach_notified_at.isoformat() if r.sla_breach_notified_at else "",
            csv_safe(r.routed_calendar.name if r.routed_calendar else ""),
            r.resolution_workflow, csv_safe(r.assignee_user_id), r.work_period,
            r.resolved_at.isoformat() if r.resolved_at else "",
            csv_safe(r.resolved_by_user_id), csv_safe(r.resolution_ts), csv_safe(r.cancellation_reason),
            r._resolution_count, r._resolution_seconds if r._resolution_seconds is not None else "",
            r._historical_breach if r.resolution_workflow else "",
        ])
    return response


# Status as plain text is hard to scan for open/urgent requests in a long
# list. Full-blown colored badges + an SLA-breach indicator belong to a
# proper design system, which is out of scope here — instead, cheap (no
# CSS/JS): an emoji marker in front of the status/urgency text, which reads
# fine in any theme (dark/light).
_STATUS_BADGES = {
    "open": _("🟢 Open"),
    "answered": _("🔵 Answered"),
    "resolved": _("✅ Resolved"),
    "closed": _("⚪ Closed"),
}
_URGENCY_BADGES = {
    "normal": _("Normal"),
    "urgent": _("🔴 Urgent"),
}


class RequestEpisodeInline(admin.TabularInline):
    """Show each open period with its own resolution deadline."""

    model = RequestEpisode
    extra = 0
    can_delete = False
    fields = ("seq", "kind", "started_at", "sla_deadline", "first_response_at",
              "ended_at", "outcome", "ended_by_user_id", "solution_link",
              "breach_notified_at", "actor_user_id")
    readonly_fields = fields

    @admin.display(description=_("End reason"))
    def outcome(self, obj):
        return {
            "resolved": _("Resolved"),
            "withdrawn": _("Request withdrawn"),
            "duplicate": _("Duplicate request"),
            "closed": _("Closed"),
            "auto_closed": _("Closed automatically"),
            "reopened": _("Reopened"),
        }.get(obj.end_reason, obj.end_reason)

    @admin.display(description=_("Solution message in Slack"))
    def solution_link(self, obj):
        return _solution_link(obj.request, obj.resolution_ts)

    def has_add_permission(self, request, obj=None):
        return False


def _solution_link(req: Request, ts: str) -> str:
    from core.services.slack_permalink import slack_archive_permalink

    if not ts or not req.source_channel_id:
        return ""
    url = slack_archive_permalink(req.source_channel_id, ts, thread_ts=req.source_root_ts)
    return format_html('<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>', url, _("Open solution"))


class RequestOutcomeFilter(admin.SimpleListFilter):
    title = _("Status")
    parameter_name = "status__exact"

    def lookups(self, request, model_admin):
        from core.services.analytics import OUTCOME_CHOICES

        return OUTCOME_CHOICES

    def queryset(self, request, queryset):
        from core.services.analytics import OUTCOME_FILTERS

        status = self.value()
        return queryset.filter(OUTCOME_FILTERS[status]) if status in OUTCOME_FILTERS else queryset


@admin.register(Request)
class RequestModelAdmin(TeamScopedAdmin):
    team_lookup = "team"
    inlines = [RequestEpisodeInline]
    list_display = (
        "id",
        "team",
        "route_label",
        "urgency_badge",
        "status_badge",
        "source_discussion",
        "internal_discussion",
        "author_name",
        "author_department",
        "current_assignee",
        "sla_deadline",
        "created_at",
    )
    list_filter = ("team", RequestOutcomeFilter, "urgency", "zone", "author_department")
    sortable_by = ("urgency_badge", "status_badge", "sla_deadline", "created_at")
    search_fields = (
        "author_user_id",
        "author_name",
        "author_department",
        "duty_user_id",
        "internal_thread_ts",
        "source_root_ts",
        "question_text",
        "question_addition",
        "assignee_user_id",
    )
    _base_readonly = (
        "team",
        "source_discussion",
        "internal_discussion",
        "source_channel_id",
        "source_root_ts",
        "source_invocation_ts",
        "internal_thread_ts",
        "author_user_id",
        "author_name",
        "author_department",
        "duty_user_id",
        "answered_by_user_id",
        "first_response_seconds",
        "question_text",
        "created_at",
        "answered_at",
        "closed_at",
        "last_activity_at",
        "sla_breach_notified_at",
        "routed_calendar",
    )
    _solution_fields = (
        "resolution_workflow",
        "internal_channel_id",
        "source_status_ts",
        "share_source_context",
        "requested_by_user_id",
        "question_addition",
        "assignee_user_id",
        "replacement_user_id",
        "work_period",
        "idle_reminded_at",
        "card_refresh_at",
        "waiting_for",
        "next_update_on",
        "resolution_ts",
        "resolved_at",
        "resolved_by_user_id",
        "cancellation_reason",
        "solution_link",
        "resolution_deadline",
    )
    readonly_fields = _base_readonly + _solution_fields
    actions = [export_requests_csv]
    date_hierarchy = "created_at"

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj is not None and obj.resolution_workflow:
            return tuple(dict.fromkeys((*fields, *(f.name for f in Request._meta.fields))))
        return fields

    def get_fieldsets(self, request, obj=None):
        if obj is None or not obj.resolution_workflow:
            return [(None, {"fields": [f for f in self.get_fields(request, obj) if f not in self._solution_fields]})]
        fields = ["team", "status_badge", "current_assignee", "resolution_deadline", "source_discussion"]
        if not obj.single_channel:
            fields.append("internal_discussion")
        if obj.resolved_at:
            fields.extend(["solution_link", "resolved_at", "resolved_by_user_id"])
        for field in ("cancellation_reason", "replacement_user_id", "waiting_for", "next_update_on"):
            if getattr(obj, field):
                fields.append(field)
        question = ["author_name", "author_user_id", "route_label", "urgency", "question_text"]
        if obj.requested_by_user_id and obj.requested_by_user_id != obj.author_user_id:
            question.append("requested_by_user_id")
        if obj.question_addition:
            question.append("question_addition")
        return [
            (None, {"fields": fields, "description": _("Use the Slack card to change the status or assignee.")}),
            (_("Question"), {"fields": question}),
            (_("Activity"), {"fields": (
                "created_at", "last_activity_at", "answered_at", "first_response_seconds", "work_period",
                "sla_breach_notified_at", "idle_reminded_at", "closed_at",
            ), "classes": ("collapse",)}),
            (_("Slack details"), {"fields": (
                "source_channel_id", "source_root_ts", "source_invocation_ts", "source_status_ts",
                "internal_channel_id", "internal_thread_ts", "single_channel",
                "share_source_context", "card_refresh_at",
                "duty_user_id", "answered_by_user_id", "routed_calendar",
            ), "classes": ("collapse",)}),
        ]

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "status":
            kwargs["choices"] = [(k, v) for k, v in db_field.choices if k != RequestStatus.RESOLVED]
        return super().formfield_for_choice_field(db_field, request, **kwargs)

    def has_change_permission(self, request, obj=None):
        return not (obj and obj.resolution_workflow) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj and obj.resolution_workflow) and super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        if queryset.filter(resolution_workflow=True).exists():
            raise PermissionDenied
        super().delete_queryset(request, queryset)

    @admin.display(description=_("Resolution deadline"))
    def resolution_deadline(self, obj):
        from core.services.sla_format import format_resolution_deadline

        return format_resolution_deadline(obj.sla_deadline, obj.team) if obj.sla_deadline else "—"

    @admin.display(description=_("Solution message in Slack"))
    def solution_link(self, obj):
        return _solution_link(obj, obj.resolution_ts)

    @admin.display(description=_("Current assignee"))
    def current_assignee(self, obj):
        if obj.owner_id and obj.owner_id == obj.duty_user_id and obj.duty_user_name:
            return f"{obj.duty_user_name} ({obj.owner_id})"
        return obj.owner_id or _("Unassigned")

    def get_queryset(self, request):
        # list_display shows team/zone on every row — without select_related
        # this is N+1 across the changelist (100+ queries/page).
        return super().get_queryset(request).select_related("team", "zone", "intake_path")

    @admin.display(description=_("Route"))
    def route_label(self, obj):
        if obj.zone_id:
            return obj.zone.name
        if obj.intake_path_id:
            return obj.intake_path.name
        return ""

    @admin.display(description=_("Status"), ordering="status")
    def status_badge(self, obj):
        if obj.resolution_workflow and obj.cancellation_reason:
            return _("Cancelled")
        if obj.resolved_at:
            return _STATUS_BADGES["resolved"]
        return _STATUS_BADGES.get(obj.status, obj.get_status_display())

    @admin.display(description=_("Source discussion"))
    def source_discussion(self, obj):
        from core.services.slack_permalink import source_thread_permalink

        if not obj.source_channel_id or not obj.source_invocation_ts:
            return _("Not available")
        return format_html('<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>',
                           source_thread_permalink(obj), _("Open source discussion"))

    @admin.display(description=_("Team discussion"))
    def internal_discussion(self, obj):
        from core.services.slack_permalink import internal_thread_permalink

        url = internal_thread_permalink(obj)
        if not url:
            return _("Not available")
        return format_html('<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>',
                           url, _("Open team discussion"))

    @admin.display(description=_("Urgency"), ordering="urgency")
    def urgency_badge(self, obj):
        return _URGENCY_BADGES.get(obj.urgency, obj.get_urgency_display())

    def has_add_permission(self, request):
        return False


class _SuperuserOnlyAdmin(admin.ModelAdmin):
    """Restrict access to administrators of the whole installation."""

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(MirrorEvent)
class MirrorEventModelAdmin(_SuperuserOnlyAdmin):
    list_display = ("id", "request", "direction", "src_ts", "dst_ts", "created_at")
    list_filter = ("direction",)
    search_fields = ("src_ts", "dst_ts")
    readonly_fields = tuple(f.name for f in MirrorEvent._meta.fields)

    def get_queryset(self, request):
        # list_display shows request on every row — without select_related
        # this is N+1 across the changelist.
        return super().get_queryset(request).select_related("request")


@admin.register(ProcessedEvent)
class ProcessedEventModelAdmin(_SuperuserOnlyAdmin):
    list_display = ("event_key", "processed_at")
    search_fields = ("event_key",)
    readonly_fields = ("event_key", "processed_at")


class BotSettingsAdminForm(forms.ModelForm):
    confirm_retention = forms.BooleanField(
        required=False, widget=forms.HiddenInput, label=_("I understand what the next cleanup will remove."),
    )

    def clean(self) -> dict[str, Any]:
        from core.services.retention import retention_impact

        cleaned = super().clean() or self.cleaned_data
        days = cleaned.get("retention_days")
        if days is not None and days < self.instance.retention_days:
            field = self.fields["confirm_retention"]
            field.help_text = str(retention_impact(days))
            field.widget = forms.CheckboxInput(attrs={"value": str(days)})
            if self.data.get(self.add_prefix("confirm_retention")) != str(days):
                self.add_error("confirm_retention", _("Review the shorter retention period and confirm it."))
        return cleaned

    class Meta:
        model = BotSettings
        fields = "__all__"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        from core.services.settings_resolver import ALL_SETTINGS, get_setting_with_source

        super().__init__(*args, **kwargs)
        sources = {"global": _("global settings"), "server": _("server configuration")}
        language = self.fields.get("language")
        if isinstance(language, forms.ChoiceField):
            language.choices = [
                (value, _("Inherit") if value == "" else label)
                for value, label in cast(list[tuple[str, Any]], language.choices)
            ]
        for name in ALL_SETTINGS.intersection(self.fields):
            value, source = get_setting_with_source(name)
            if isinstance(value, bool):
                value = _("Yes") if value else _("No")
            elif value in (None, ""):
                value = _("Not set")
            self.fields[name].help_text += " " + _(
                "Current value: %(value)s (%(source)s)."
            ) % {"value": value, "source": sources[source]}


@admin.register(BotSettings)
class BotSettingsModelAdmin(admin.ModelAdmin):
    """Global singleton settings; accessible only to superusers."""

    form = BotSettingsAdminForm

    fieldsets = (
        (_("Trigger"), {"fields": ("trigger_prefix",)}),
        (_("Language"), {
            "fields": ("language",),
            "description": _(
                "Language of the bot messages in Slack. Empty — the "
                "<code>BOT_LANGUAGE</code> environment variable is used "
                "(English by default). A team can override it on its own page, "
                "in the «Team settings» section."
            ),
        }),
        (_("SLA and working hours"), {
            "fields": (
                "sla_normal_hours",
                "sla_urgent_hours",
                "work_day_start",
                "work_day_end",
                "skip_weekends",
            ),
        }),
        (_("Automatic closing"), {
            "fields": ("auto_close_hours", "auto_close_clarify_hours"),
        }),
        (_("Data retention"), {
            "fields": ("retention_days", "confirm_retention"),
            "description": _(
                "Applies to all teams. Zero makes data eligible for the next cleanup. "
                "Shortening the period requires confirmation."
            ),
        }),
        (_("Command limits"), {
            "fields": ("rate_limit_per_user_per_min",),
        }),
        (_("Connections and diagnostics"), {
            "fields": ("gcal_timeout_sec", "slack_department_field_id"),
            "classes": ("collapse",),
        }),
        (_("Operational notifications"), {
            "fields": (
                "ops_alert_channel_id",
                "ops_alerts_enabled",
                "ops_digest_enabled",
            ),
            "description": _(
                "Failure alerts are checked hourly; the weekly digest is sent on Monday. "
                "Set a channel here or in the server configuration. Without a channel, nothing is sent."
            ),
        }),
        (_("Downtime mode"), {
            "fields": ("downtime_mode", "downtime_message"),
            "description": _(

                    "While enabled, commands for all teams receive only the message below. New request forms, "
                    "requests and forwarding are paused. Turn this mode off when the service is ready to accept"
                    " requests."
            ),
        }),
        (_("System"), {"fields": ("updated_at",), "classes": ("collapse",)}),
    )
    readonly_fields = ("updated_at",)

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser and not BotSettings.objects.exists()

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        from django.shortcuts import redirect

        if request.GET:
            return super().changelist_view(request, extra_context)
        obj = BotSettings.objects.first()
        if obj is not None:
            return redirect("admin:core_botsettings_change", obj.pk)
        if self.has_add_permission(request):
            return redirect("admin:core_botsettings_add")
        return super().changelist_view(request, extra_context)


@admin.register(TeamMembership)
class TeamMembershipModelAdmin(admin.ModelAdmin):

    list_display = ("user", "team")
    list_filter = ("team",)
    search_fields = ("user__username", "team__trigger")
    autocomplete_fields = ()

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(TeamGroupMembership)
class TeamGroupMembershipModelAdmin(TeamMembershipModelAdmin):
    list_display = ("group", "team")
    search_fields = ("group__name", "team__trigger")


@admin.register(DutyMember)
class DutyMemberModelAdmin(TeamScopedAdmin):
    def get_model_perms(self, request: HttpRequest) -> dict[str, bool]:
        return {}

    team_lookup = "team"
    list_display = ("team", "display_name", "slack_user_id", "is_active")
    list_filter = ("team", "is_active")
    search_fields = ("display_name", "slack_user_id")
    ordering = ("team", "display_name")
    sortable_by = ("display_name", "is_active")
    fieldsets = (
        (None, {
            "fields": ("team", "display_name", "slack_user_id", "is_active"),
            "description": _(
                "Add duty officers with their Slack user IDs here, then assign their shifts in the duty schedule."
            ),
        }),
    )


@admin.register(DutyRosterEntry)
class DutyRosterEntryModelAdmin(TeamScopedAdmin):
    def get_model_perms(self, request: HttpRequest) -> dict[str, bool]:
        return {}

    team_lookup = "team"
    change_list_template = "admin/core/dutyrosterentry/change_list.html"
    list_display = ("team", "date", "role", "member", "source")
    list_filter = ("team", "role", "source")
    search_fields = ("member__display_name", "member__slack_user_id")
    ordering = ("team", "-date", "role")
    sortable_by = ("date", "role")
    fieldsets = (
        (None, {
            "fields": ("team", "date", "role", "member", "source"),
            "description": _(

                    "The bot first looks for a duty shift for the selected role and date, then checks the "
                    "fallback calendar. Calendar and Sheets shifts are managed by their hourly synchronization."
                    " Changing a shift source to «Manual» stops automatic updates and deletion for that shift."
            ),
        }),
    )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "member":
            entry_id = request.resolver_match.kwargs.get("object_id")
            entry = (
                DutyRosterEntry.objects.filter(pk=entry_id).first() if entry_id else None
            )
            if entry is not None:
                kwargs["queryset"] = DutyMember.objects.filter(team_id=entry.team_id)
            elif not request.user.is_superuser:
                kwargs["queryset"] = DutyMember.objects.filter(
                    team_id__in=_user_team_ids(request.user)
                )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(IntakePath)
class IntakePathModelAdmin(TreeBuilderReturnMixin, TeamScopedAdmin):
    """Hidden from the sidebar/app_index —
    `get_model_perms` → `{}`, the same pattern as `IntakeOutcomeLogModelAdmin`
    below. The full lifecycle (create/rename/outcome/ordering/active flag/
    import) is covered by the intake tree view (`/admin/intake-tree/`); the
    direct admin URL and `has_*_permission` are left untouched — superuser
    access, old bookmarks, and the "Full edit →" link from the tree keep
    working."""

    def get_model_perms(self, request: HttpRequest) -> dict[str, bool]:
        return {}

    team_lookup = "team"
    list_display = (
        "team",
        "name",
        "description",
        "outcome_type",
        "is_urgent_flow",
        "sort_order",
        "is_active",
    )
    list_filter = ("team", "is_active", "is_urgent_flow")
    search_fields = ("name", "description")
    ordering = ("team", "sort_order", "name")
    sortable_by = ("name", "sort_order", "is_active")
    fieldsets = (
        (None, {
            "fields": ("team", "name", "description"),
            "description": _(

                    "Active request types are offered at the first step in Slack. For example: «Ask a "
                    "question», «Report a problem», «Suggest an idea»."
            ),
        }),
        (_("Behavior"), {
            "fields": ("is_urgent_flow", "sort_order", "is_active"),
        }),
        (_("Duty officer"), {
            "fields": ("duty_role", "duty_calendar"),
            "description": _(
                "The bot checks the schedule for the selected role and date first, then uses the fallback "
                "calendar."),
        }),
        (_("Bot action"), {
            "fields": ("outcome_type", "target_channel_id", "template"),
            "description": _("Optional. Select a bot action to skip topic selection for this request type."),
        }),
    )

    def get_fieldsets(self, request: HttpRequest, obj: Any = None) -> Any:
        fieldsets = super().get_fieldsets(request, obj)
        hint_html = _duty_role_datalist_html(request, obj)
        script_html = _build_outcome_visibility_script()
        # Live «X/N» counter under name/description — the same limit
        # (`MAX_OPTION_TEXT_LENGTH`) as `IntakePath.clean()`. The name is
        # only held to the stricter title limit (24) when the path actually
        # goes to step 2; update it immediately when the action changes.
        counter_html = _build_char_counter_script(
            {"name": MAX_OPTION_TEXT_LENGTH, "description": MAX_OPTION_TEXT_LENGTH}
        )
        counter_html += (
            "<script>document.addEventListener('DOMContentLoaded',function(){"
            "var name=document.getElementById('id_name');"
            "var action=document.getElementById('id_outcome_type');"
            "if(!name||!action)return;"
            "function updateTitleLimit(){"
            "var limit=action.value?75:24;"
            "var counter=name.nextElementSibling;"
            "if(!counter||!counter.classList.contains('scb-char-counter'))return;"
            "counter.textContent=name.value.length+'/'+limit;"
            "counter.style.color=name.value.length>limit?'#ba2121':'#666';"
            "}"
            "name.addEventListener('input',updateTitleLimit);"
            "action.addEventListener('change',updateTitleLimit);"
            "updateTitleLimit();"
            "});</script>"
        )
        updated = []
        for name, opts in fieldsets:
            if name is None:
                opts = {**opts, "description": mark_safe(str(opts.get("description", "")) + counter_html)}
            elif name == _("Duty officer"):
                opts = {**opts, "description": mark_safe(str(opts["description"]) + hint_html)}
            elif name == _("Bot action"):
                opts = {**opts, "description": mark_safe(str(opts["description"]) + script_html)}
            updated.append((name, opts))
        return tuple(updated)

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == "duty_role" and field is not None:
            field.widget.attrs["list"] = _DUTY_ROLE_DATALIST_ID
        elif db_field.name == "name" and field is not None:
            field.help_text = (
                f"{field.help_text} "
                + str(
                    _(

                            "Maximum %(option_limit)d characters. Without a bot action at the request type "
                            "level, the name also titles the topic selection window, where Slack allows "
                            "%(title_limit)d characters."
                    )
                    % {
                        "option_limit": MAX_OPTION_TEXT_LENGTH,
                        "title_limit": MAX_MODAL_TITLE_LENGTH,
                    }
                )
            )
        elif db_field.name == "description" and field is not None:
            _append_slack_limit_help_text(field, MAX_OPTION_TEXT_LENGTH)
        return field

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        path_id = request.resolver_match.kwargs.get("object_id")
        path = IntakePath.objects.filter(pk=path_id).first() if path_id else None
        if db_field.name == "duty_calendar":
            if path is not None:
                kwargs["queryset"] = DutyCalendar.objects.filter(team_id=path.team_id)
            elif not request.user.is_superuser:
                kwargs["queryset"] = DutyCalendar.objects.filter(team_id__in=_user_team_ids(request.user))
        elif db_field.name == "template":
            if path is not None:
                kwargs["queryset"] = IntakeTemplate.objects.filter(team_id=path.team_id)
            elif not request.user.is_superuser:
                kwargs["queryset"] = IntakeTemplate.objects.filter(team_id__in=_user_team_ids(request.user))
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(IntakeTemplate)
class IntakeTemplateModelAdmin(TreeBuilderReturnMixin, TeamScopedAdmin):

    def get_model_perms(self, request: HttpRequest) -> dict[str, bool]:
        return {}

    team_lookup = "team"
    list_display = ("team", "key")
    list_filter = ("team",)
    search_fields = ("key", "text")
    ordering = ("team", "key")
    fieldsets = (
        (None, {
            "fields": ("team", "key"),
            "description": _(
                "The template key is an internal name. Users see the reply text only."
            ),
        }),
        (_("Reply text"), {
            "fields": ("text",),
            "description": _(
                "The exact text the user will see as the reply. "
                "Placeholders: {duty_mention}, {channel_link}, {user}."
            ),
        }),
    )

    def get_fieldsets(self, request, obj=None):
        # Live «X/N» counter under «Text» — the same limit
        # (`MAX_TEMPLATE_TEXT_LENGTH`) as `IntakeTemplate.clean()`.
        fieldsets = super().get_fieldsets(request, obj)
        counter_html = _build_char_counter_script({"text": MAX_TEMPLATE_TEXT_LENGTH})
        updated = []
        for name, opts in fieldsets:
            if name == _("Reply text"):
                opts = {**opts, "description": mark_safe(str(opts["description"]) + counter_html)}
            updated.append((name, opts))
        return tuple(updated)

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == "text" and field is not None:
            _append_slack_limit_help_text(field, MAX_TEMPLATE_TEXT_LENGTH)
        return field


@admin.register(IntakeOutcomeLog)
class IntakeOutcomeLogModelAdmin(TeamScopedAdmin):

    team_lookup = "team"

    def get_model_perms(self, request: HttpRequest) -> dict[str, bool]:
        return {}

    list_display = (
        "team",
        "intake_path",
        "zone",
        "outcome_type",
        "slack_user_id",
        "source_channel_id",
        "created_at",
    )
    list_filter = ("team", "outcome_type", "intake_path")
    search_fields = ("slack_user_id", "source_channel_id", "message_ts")
    ordering = ("-created_at",)
    sortable_by = ("created_at",)
    date_hierarchy = "created_at"
    readonly_fields = tuple(f.name for f in IntakeOutcomeLog._meta.fields)

    def get_queryset(self, request):
        # list_display shows intake_path/zone on every row — without
        # select_related this is N+1 across the changelist.
        return super().get_queryset(request).select_related("team", "intake_path", "zone")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        if request.user.is_superuser:
            return True
        return False


from django.urls import path  # noqa: E402

from core.dashboards import (  # noqa: E402
    config_export_view,
    config_import_view,
    connectivity_check_view,
    duty_page_add_member_view,
    duty_page_assign_cell_view,
    duty_page_clear_cell_view,
    duty_page_edit_member_view,
    duty_page_import_csv_view,
    duty_page_purge_past_view,
    duty_page_resolve_member_view,
    duty_page_sync_gcal_view,
    duty_page_sync_sheet_view,
    duty_page_view,
    duty_roster_gcal_sync_view,
    duty_roster_import_view,
    duty_roster_sheet_sync_view,
    form_preview_view,
    intake_schema_import_example_view,
    intake_schema_import_view,
    intake_tree_add_department_view,
    intake_tree_add_path_view,
    intake_tree_add_zone_view,
    intake_tree_attach_zone_new_path_view,
    intake_tree_attach_zone_view,
    intake_tree_confirm_deactivate_path_view,
    intake_tree_edit_path_outcome_view,
    intake_tree_edit_template_view,
    intake_tree_edit_zone_outcome_view,
    intake_tree_move_path_view,
    intake_tree_move_zone_view,
    intake_tree_rename_path_view,
    intake_tree_rename_zone_view,
    intake_tree_toggle_path_view,
    intake_tree_toggle_urgent_flow_view,
    intake_tree_toggle_zone_view,
    intake_tree_view,
    member_load_view,
    setup_checklist,
    team_load_view,
)

_original_admin_get_urls = admin.site.get_urls


def _admin_get_urls() -> list:
    from core.team_management import team_access_view, team_delete_view, teams_view

    custom = [
        path("teams/", admin.site.admin_view(teams_view), name="teams"),
        path("teams/<int:team_id>/delete/", admin.site.admin_view(team_delete_view), name="team_delete"),
        path("team-access/", admin.site.admin_view(team_access_view), name="team_access"),
        path(
            "analytics/team-load/",
            admin.site.admin_view(team_load_view),
            name="analytics_team_load",
        ),
        path(
            "analytics/member-load/",
            admin.site.admin_view(member_load_view),
            name="analytics_member_load",
        ),
        path(
            "form-preview/",
            admin.site.admin_view(form_preview_view),
            name="form_preview",
        ),
        # Tree preview: path → domain → outcome for a team, read-only.
        path(
            "intake-tree/",
            admin.site.admin_view(intake_tree_view),
            name="intake_tree",
        ),
        # Tree-builder mini-actions right from the preview page above — all
        # POST-only (see the block's docstring in core/dashboards.py,
        # `_TreeFormRollback`).
        path(
            "intake-tree/paths/add/",
            admin.site.admin_view(intake_tree_add_path_view),
            name="intake_tree_add_path",
        ),
        path(
            "intake-tree/paths/<int:path_id>/toggle/",
            admin.site.admin_view(intake_tree_toggle_path_view),
            name="intake_tree_toggle_path",
        ),
        # «Urgent path» toggle — next to activate/deactivate in the request
        # type's row of actions.
        path(
            "intake-tree/paths/<int:path_id>/toggle-urgent/",
            admin.site.admin_view(intake_tree_toggle_urgent_flow_view),
            name="intake_tree_toggle_urgent_flow",
        ),
        path(
            "intake-tree/paths/<int:path_id>/zones/add/",
            admin.site.admin_view(intake_tree_add_zone_view),
            name="intake_tree_add_zone",
        ),
        path(
            "intake-tree/zones/<int:zone_id>/toggle/",
            admin.site.admin_view(intake_tree_toggle_zone_view),
            name="intake_tree_toggle_zone",
        ),
        path(
            "intake-tree/zones/<int:zone_id>/departments/add/",
            admin.site.admin_view(intake_tree_add_department_view),
            name="intake_tree_add_department",
        ),
        path(
            "intake-tree/zones/<int:zone_id>/outcome/",
            admin.site.admin_view(intake_tree_edit_zone_outcome_view),
            name="intake_tree_edit_zone_outcome",
        ),
        path(
            "intake-tree/paths/<int:path_id>/outcome/",
            admin.site.admin_view(intake_tree_edit_path_outcome_view),
            name="intake_tree_edit_path_outcome",
        ),
        # Ordering/rename/orphans — the same POST-only pattern as the
        # tree-builder endpoints above.
        path(
            "intake-tree/paths/<int:path_id>/move/<str:direction>/",
            admin.site.admin_view(intake_tree_move_path_view),
            name="intake_tree_move_path",
        ),
        path(
            "intake-tree/zones/<int:zone_id>/move/<str:direction>/",
            admin.site.admin_view(intake_tree_move_zone_view),
            name="intake_tree_move_zone",
        ),
        path(
            "intake-tree/paths/<int:path_id>/rename/",
            admin.site.admin_view(intake_tree_rename_path_view),
            name="intake_tree_rename_path",
        ),
        path(
            "intake-tree/zones/<int:zone_id>/rename/",
            admin.site.admin_view(intake_tree_rename_zone_view),
            name="intake_tree_rename_zone",
        ),
        path(
            "intake-tree/templates/<int:template_id>/edit/",
            admin.site.admin_view(intake_tree_edit_template_view),
            name="intake_tree_edit_template",
        ),
        path(
            "intake-tree/paths/<int:path_id>/confirm-deactivate/",
            admin.site.admin_view(intake_tree_confirm_deactivate_path_view),
            name="intake_tree_confirm_deactivate_path",
        ),
        path(
            "intake-tree/zones/<int:zone_id>/attach/",
            admin.site.admin_view(intake_tree_attach_zone_view),
            name="intake_tree_attach_zone",
        ),
        path(
            "intake-tree/zones/<int:zone_id>/attach/new-path/",
            admin.site.admin_view(intake_tree_attach_zone_new_path_view),
            name="intake_tree_attach_zone_new_path",
        ),
        path(
            "intake-schema/import/",
            admin.site.admin_view(intake_schema_import_view),
            name="intake_schema_import",
        ),
        path(
            "intake-schema/import/example.csv",
            admin.site.admin_view(intake_schema_import_example_view),
            name="intake_schema_import_example",
        ),
        # Export/import of the ENTIRE configuration (all teams) as one JSON —
        # dev→prod migration and backups. Superuser-only is checked inside
        # the view (see `core.dashboards.config_export_view`).
        path(
            "config/export/",
            admin.site.admin_view(config_export_view),
            name="config_export",
        ),
        path(
            "config/import/",
            admin.site.admin_view(config_import_view),
            name="config_import",
        ),
        # Connectivity check with a team.
        path(
            "team/<int:team_id>/connectivity-check/",
            admin.site.admin_view(connectivity_check_view),
            name="connectivity_check",
        ),
        # CSV import of the duty roster, linked from the DutyRosterEntry
        # changelist.
        path(
            "duty-roster/import/",
            admin.site.admin_view(duty_roster_import_view),
            name="duty_roster_import",
        ),
        # Manual run of the roster sync from Google Calendar, linked from the
        # DutyRosterEntry changelist, same pattern as the CSV import.
        path(
            "duty-roster/gcal-sync/",
            admin.site.admin_view(duty_roster_gcal_sync_view),
            name="duty_roster_gcal_sync",
        ),
        # Manual run of the roster sync from a published Google Sheets CSV,
        # linked from the DutyRosterEntry changelist, same pattern as the
        # CSV import/GCal sync above.
        path(
            "duty-roster/sheet-sync/",
            admin.site.admin_view(duty_roster_sheet_sync_view),
            name="duty_roster_sheet_sync",
        ),
        # Unified "duty roster" page: one entry point instead of the three
        # sidebar items above — `core/admin_order.py` no longer links to them
        # directly, but the views/URLs themselves stay functional (direct
        # links, old bookmarks).
        path(
            "duty/",
            admin.site.admin_view(duty_page_view),
            name="duty_page",
        ),
        path(
            "duty/members/<int:team_id>/add/",
            admin.site.admin_view(duty_page_add_member_view),
            name="duty_page_add_member",
        ),
        path(
            "duty/members/<int:team_id>/resolve/",
            admin.site.admin_view(duty_page_resolve_member_view),
            name="duty_page_resolve_member",
        ),
        path(
            "duty/members/<int:team_id>/edit/",
            admin.site.admin_view(duty_page_edit_member_view),
            name="duty_page_edit_member",
        ),
        path(
            "duty/cell/<int:team_id>/<str:day>/<str:role>/assign/",
            admin.site.admin_view(duty_page_assign_cell_view),
            name="duty_page_assign_cell",
        ),
        path(
            "duty/cell/<int:team_id>/<str:day>/<str:role>/clear/",
            admin.site.admin_view(duty_page_clear_cell_view),
            name="duty_page_clear_cell",
        ),
        path(
            "duty/purge-past/<int:team_id>/",
            admin.site.admin_view(duty_page_purge_past_view),
            name="duty_page_purge_past",
        ),
        path(
            "duty/import/<int:team_id>/",
            admin.site.admin_view(duty_page_import_csv_view),
            name="duty_page_import_csv",
        ),
        path(
            "duty/sync-gcal/<int:team_id>/",
            admin.site.admin_view(duty_page_sync_gcal_view),
            name="duty_page_sync_gcal",
        ),
        path(
            "duty/sync-sheet/<int:team_id>/",
            admin.site.admin_view(duty_page_sync_sheet_view),
            name="duty_page_sync_sheet",
        ),
    ]
    return custom + _original_admin_get_urls()


admin.site.get_urls = _admin_get_urls  # type: ignore[method-assign]


_original_admin_index = admin.site.index


def _admin_index(request: HttpRequest, extra_context: dict[str, Any] | None = None) -> TemplateResponse:
    extra_context = dict(extra_context or {})
    if request.user.is_authenticated:
        extra_context["setup_checklist"] = setup_checklist(request.user, request.GET.get("team"))
    return _original_admin_index(request, extra_context)


admin.site.index = _admin_index  # type: ignore[method-assign]


from core.admin_order import build_menu_models, navigation_team_id  # noqa: E402


def _reorder_core_admin_menu(app_list: list, is_superuser: bool) -> list:
    """Groups the `core` section's menu items by chapter (`build_menu_models`)
    and moves system Django apps (`auth` — Users/Groups, visible to
    superusers only via built-in permissions) to the end of the list —
    "system" stuff at the very bottom of the sidebar.

    `is_superuser` is threaded through to `build_menu_models` so the "Debug /
    logs" chapter is visible to superusers only."""
    for app in app_list:
        if app.get("app_label") == "core":
            app["models"] = build_menu_models(app.get("models") or [], is_superuser)
    app_list.sort(key=lambda app: 0 if app.get("app_label") == "core" else 1)
    return app_list


_original_admin_get_app_list = admin.AdminSite.get_app_list


def _admin_get_app_list(
    self: admin.AdminSite, request: HttpRequest, app_label: str | None = None
) -> list:
    app_list = _reorder_core_admin_menu(
        _original_admin_get_app_list(self, request, app_label),
        request.user.is_superuser,
    )
    team_id = navigation_team_id(request)
    if team_id is not None:
        task_models = {
            "Request": "team__id__exact",
            "view-teams": "team", "view-duty_page": "team", "view-intake_tree": "team",
            "view-analytics_team_load": "team", "view-analytics_member_load": "team",
            "view-team_access": "team",
        }
        for app in app_list:
            if app.get("app_label") == "core":
                for item in app["models"]:
                    param = task_models.get(item["object_name"])
                    if param:
                        item["admin_path"] = item["admin_url"]
                        item["admin_url"] += f"?{param}={team_id}"
    return app_list


admin.AdminSite.get_app_list = _admin_get_app_list  # type: ignore[method-assign]
