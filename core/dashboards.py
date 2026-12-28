"""Team setup, routing, calendars and reporting views."""

from __future__ import annotations

import json
from datetime import date, datetime, time
from functools import wraps
from typing import Any, cast
from collections.abc import Callable

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Min, Prefetch, QuerySet
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.utils.text import slugify
from django.utils.translation import gettext as _
# Class-level field labels must be lazy so each request uses its own language.
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_GET, require_http_methods

from core.admin_order import positive_id
from core.models import (
    DutyCalendar,
    DutyCalendarShift,
    DutyMember,
    DutyRosterEntry,
    DutyRosterEntrySource,
    IntakeOutcomeLog,
    IntakePath,
    IntakeTemplate,
    Request,
    RequestUrgency,
    Team,
    Zone,
    ZoneOutcomeType,
)
from core.services import analytics
from core.services.config_export import build_export_payload
from core.services.config_import import (
    ConfigImportFormatError,
    ConfigImportReport,
    ConfigSchemaVersionError,
    apply_config_import,
    parse_config_payload,
)
from core.services.duty.gcal_sync import DEFAULT_DAYS_AHEAD, sync_team_roster
from core.services.duty.matrix import build_month_matrix, distinct_roles, duty_role_sets
from core.services.duty.shifts import CurrentShifts
from core.services.duty.roster_import import CSV_IMPORT_COLUMNS, import_roster_csv
from core.services.duty.roster import team_timezone, team_today
from core.services.duty.sheet_sync import expected_columns, sync_team_sheet
from core.services.duty.sync_status import SyncStatus, sync_status
from core.services.duty.today import build_today_shifts
from core.services.intake import (
    MAX_MODAL_TITLE_LENGTH,
    MAX_RADIO_OPTIONS,
    MAX_STATIC_SELECT_OPTIONS,
    format_duty_mention,
    has_direct_outcome,
    outcome_problems,
    instant_reply,
    request_duty_role,
    resolve_outcome,
    valid_channel_target,
    validate_template_placeholders,
)
from core.services.intake_import import (
    EXAMPLE_CSV,
    MAPPING_EXAMPLES,
    IntakeImportFormatError,
    IntakeImportReport,
    ImportRow,
    apply_import,
    parse_rows,
)
from core.services.intake_choices import build_choices, build_modal_choices, build_zone_choices, plain_text
from core.services.settings_resolver import get_sla_hours, get_trigger_prefix
from core.services.slack_setup_check import run_connectivity_check
from core.team_management import setup_permissions


def require_model_perm(*codenames: str) -> Callable[[Callable], Callable]:
    """Require the same model permission as the corresponding admin view."""

    def decorator(view_func: Callable) -> Callable:
        @wraps(view_func)
        def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if not request.user.has_perms(codenames):
                raise PermissionDenied
            return view_func(request, *args, **kwargs)

        wrapper._requires_model_perm = codenames  # type: ignore[attr-defined]
        return wrapper

    return decorator


def _svg_empty() -> str:
    return mark_safe(
        '<p style="color:var(--body-quiet-color)">'
        f'{escape(_("No requests for the selected period."))}</p>'
    )


def grouped_bar_chart(rows: list[dict[str, Any]]) -> str:
    if not rows or all(r["created"] == 0 and r["answered"] == 0 for r in rows):
        return _svg_empty()

    n = len(rows)
    group_w = max(10, min(34, 720 // n))
    bar_w = max(3, (group_w - 4) // 2)
    plot_h = 170
    pad_left, pad_bottom, pad_top = 34, 26, 10
    width = pad_left + n * group_w + 8
    height = plot_h + pad_bottom + pad_top
    vmax = max(max(r["created"], r["answered"]) for r in rows) or 1

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'style="max-width:{max(width, 320)}px;font-size:9px" '
        f'role="img" aria-label="{escape(_("Created/answered by day chart"))}">'
    ]
    base_y = pad_top + plot_h
    parts.append(
        f'<line x1="{pad_left}" y1="{base_y}" x2="{width - 4}" y2="{base_y}" '
        'stroke="var(--border-color)" stroke-width="1"/>'
    )
    parts.append(
        f'<text x="{pad_left - 6}" y="{pad_top + 6}" text-anchor="end" '
        f'fill="var(--body-fg)">{vmax}</text>'
    )
    parts.append(
        f'<text x="{pad_left - 6}" y="{base_y}" text-anchor="end" '
        'fill="var(--body-fg)">0</text>'
    )

    label_step = max(1, n // 10)
    for i, r in enumerate(rows):
        gx = pad_left + i * group_w + 2
        h_created = int(r["created"] / vmax * plot_h)
        h_answered = int(r["answered"] / vmax * plot_h)
        parts.append(
            f'<rect x="{gx}" y="{base_y - h_created}" width="{bar_w}" '
            f'height="{h_created}" fill="var(--primary)">'
            f'<title>{date_format(r["day"], "d E")}: '
            f'{escape(_("created %(n)s") % {"n": r["created"]})}</title></rect>'
        )
        parts.append(
            f'<rect x="{gx + bar_w + 1}" y="{base_y - h_answered}" width="{bar_w}" '
            f'height="{h_answered}" fill="var(--link-fg)">'
            f'<title>{date_format(r["day"], "d E")}: '
            f'{escape(_("answered %(n)s") % {"n": r["answered"]})}</title></rect>'
        )
        if i % label_step == 0:
            parts.append(
                f'<text x="{gx + bar_w}" y="{base_y + 14}" text-anchor="middle" '
                f'fill="var(--body-quiet-color)">{r["day"].day}</text>'
            )
    parts.append("</svg>")
    parts.append(
        '<p style="font-size:11px;color:var(--body-quiet-color)">'
        '<span style="color:var(--primary)">\u25a0</span> '
        f'{escape(_("Created"))}&nbsp;&nbsp;'
        '<span style="color:var(--link-fg)">\u25a0</span> '
        f'{escape(_("Answered"))}</p>'
    )
    return mark_safe("".join(parts))


def horizontal_bar_chart(
    items: list[tuple[str, int]], *, top: int = 15
) -> str:
    items = [it for it in items if it[1] > 0][:top]
    if not items:
        return _svg_empty()

    row_h = 22
    pad_top, pad_bottom = 6, 6
    label_w = 150
    bar_max = 300
    width = label_w + bar_max + 50
    height = pad_top + pad_bottom + len(items) * row_h
    vmax = max(v for _label, v in items) or 1

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'style="max-width:{width}px;font-size:11px" role="img" '
        'aria-label="' + escape(_("Answers by duty officer")) + '">'
    ]
    for i, (label, value) in enumerate(items):
        y = pad_top + i * row_h
        bar_len = max(2, int(value / vmax * bar_max))
        parts.append(
            f'<text x="0" y="{y + row_h - 7}" fill="var(--body-fg)">'
            f"{escape(label[:24])}</text>"
        )
        parts.append(
            f'<rect x="{label_w}" y="{y + 3}" width="{bar_len}" '
            f'height="{row_h - 8}" fill="var(--primary)" rx="2"/>'
        )
        parts.append(
            f'<text x="{label_w + bar_len + 5}" y="{y + row_h - 7}" '
            f'fill="var(--body-fg)">{value}</text>'
        )
    parts.append("</svg>")
    return mark_safe("".join(parts))


def _resolve_team_filter(request: HttpRequest, teams_qs: QuerySet[Team]) -> Team | None:
    """Resolve the requested team within the caller's allowed set."""
    raw = request.GET.get("team")
    if not raw:
        return None
    return get_object_or_404(teams_qs, pk=positive_id(raw))


def _resolve_zone_filter(request: HttpRequest, zones_qs: QuerySet[Zone]) -> Zone | None:
    raw = request.GET.get("zone")
    if not raw:
        return None
    try:
        zone_id = int(raw)
    except (TypeError, ValueError):
        return None
    return zones_qs.filter(id=zone_id).first()


def _common_context(request: HttpRequest) -> dict[str, Any]:
    d_from, d_to = analytics.resolve_period(
        request.GET.get("from"), request.GET.get("to")
    )
    teams = list(analytics.scoped_teams(request.user))
    selected_team = _resolve_team_filter(request, analytics.scoped_teams(request.user))
    return {
        "date_from": d_from,
        "date_to": d_to,
        "date_from_str": d_from.isoformat(),
        "date_to_str": d_to.isoformat(),
        "teams": teams,
        "selected_team": selected_team,
        **admin.site.each_context(request),
    }


def team_load_view(request: HttpRequest) -> HttpResponse:
    ctx = _common_context(request)
    qs = analytics.scoped_request_qs(request.user)
    qs = analytics.filter_period(qs, ctx["date_from"], ctx["date_to"])

    if ctx["selected_team"]:
        qs = qs.filter(team=ctx["selected_team"])

    urgency = request.GET.get("urgency") or ""
    status = request.GET.get("status") or ""
    if urgency in RequestUrgency.values:
        qs = qs.filter(urgency=urgency)
    if status in analytics.OUTCOME_FILTERS:
        qs = qs.filter(analytics.OUTCOME_FILTERS[status])

    zone_choices = analytics.scoped_zones(request.user, ctx["selected_team"])
    selected_zone = _resolve_zone_filter(request, zone_choices)
    if selected_zone:
        qs = qs.filter(zone=selected_zone)

    team_rows = analytics.team_load(qs)
    team_objs = {t.id: t for t in ctx["teams"]}
    commands = {t.id: f"{get_trigger_prefix(t)}{t.trigger}" for t in team_objs.values()}
    zone_rows = analytics.zone_breakdown(qs)
    for row in zone_rows:
        row["command"] = commands.get(row["team"], "")
    for row in team_rows:
        row["command"] = commands.get(row["team"], "")
        team = team_objs.get(row["team"])
        if team is not None:
            row["sla_normal_hours"] = get_sla_hours(team, "normal")
            row["sla_urgent_hours"] = get_sla_hours(team, "urgent")

    ctx.update(
        {
            "title": _("Team load"),
            "summary": analytics.summary(qs),
            "team_rows": team_rows,
            "zone_rows": zone_rows,
            "daily_chart": grouped_bar_chart(
                analytics.daily_activity(qs, ctx["date_from"], ctx["date_to"])
            ),
            "urgency_choices": RequestUrgency.choices,
            "status_choices": analytics.OUTCOME_CHOICES,
            "zone_choices": zone_choices,
            "selected_urgency": urgency,
            "selected_status": status,
            "selected_zone": selected_zone,
        }
    )
    return render(request, "admin/analytics/team_load.html", ctx)


def member_load_view(request: HttpRequest) -> HttpResponse:
    ctx = _common_context(request)
    qs = analytics.scoped_request_qs(request.user)
    qs = analytics.filter_period(qs, ctx["date_from"], ctx["date_to"])

    if ctx["selected_team"]:
        qs = qs.filter(team=ctx["selected_team"])

    member = (request.GET.get("member") or "").strip()
    if member:
        from django.db.models import Q

        from core.models import RequestEpisode

        historical_resolutions = RequestEpisode.objects.filter(
            ended_by_user_id=member, end_reason="resolved",
        ).values("request_id")
        qs = qs.filter(Q(duty_user_id=member) | Q(answered_by_user_id=member)
                       | Q(assignee_user_id=member) | Q(resolved_by_user_id=member)
                       | Q(pk__in=historical_resolutions))

    member_rows = analytics.member_load(qs)
    chart_items = [
        (m["display_name"] or m["user_id"], m["answered_count"]) for m in member_rows
    ]

    ctx.update(
        {
            "title": _("Member load"),
            "member_rows": member_rows,
            "answers_chart": horizontal_bar_chart(chart_items),
            "selected_member": member,
        }
    )
    return render(request, "admin/analytics/member_load.html", ctx)


def _preview_action(
    owner: Zone | IntakePath, roster: CurrentShifts, *, resolution: bool, path: IntakePath | None = None,
) -> dict[str, Any]:
    if owner.outcome_type == ZoneOutcomeType.MIRROR:
        return {"is_form": True, "preview_text": "", "notification": ""}
    recipients = roster.get(
        owner.duty_role or "default", owner.duty_calendar_id, path.duty_calendar_id if path else None,
    )
    reply = instant_reply(
        resolve_outcome(owner), duty_mention=" ".join(format_duty_mention(m.slack_user_id) for m in recipients.members),
        user=str(_("@you")), resolution_workflow=resolution,
    )
    return {"is_form": False, "preview_text": reply.text, "notification": reply.notification}


def _preview_recipient(
    roster: CurrentShifts | None, path: IntakePath | None = None,
    zone: Zone | None = None, department: Zone | None = None,
) -> dict[str, str]:
    role = request_duty_role(path, zone, department)
    recipients = roster.get(
        role, zone.duty_calendar_id if zone else None, path.duty_calendar_id if path else None,
    ) if roster else None
    return {"role": role, "display": recipients.display if recipients else ""}


def _build_wizard_preview(team: Team | None) -> dict[str, Any]:
    zones: list[Zone] = []
    wizard_paths: list[dict[str, Any]] = []
    has_paths = False
    choices = build_choices([], allow_unsure=False)
    roster = None
    zone_recipients = []
    if team is not None:
        roster = CurrentShifts(team)
        active_paths = list(
            team.intake_paths.filter(is_active=True).select_related("template").order_by("sort_order", "name")
        )
        has_paths = bool(active_paths)
        choices = build_choices(active_paths, allow_unsure=team.resolution_workflow,
                                resolution_workflow=team.resolution_workflow)
        if has_paths:
            by_id = {choice["id"]: choice for choice in choices.entries}
            visible_ids = [path.id for path in active_paths if str(path.id) in by_id]
            children = team.zones.filter(is_active=True).order_by("sort_order", "name")
            topics = (
                team.zones.filter(intake_path_id__in=visible_ids, is_active=True, parent__isnull=True)
                .select_related("template").prefetch_related(Prefetch("children", queryset=children))
                .order_by("sort_order", "name")
            )
            by_path: dict[int, list[Zone]] = {}
            for topic in topics:
                if topic.intake_path_id is not None:
                    by_path.setdefault(topic.intake_path_id, []).append(topic)
            for path in active_paths:
                if str(path.id) not in by_id:
                    continue
                path_zones = by_path.get(path.id, [])
                zone_choices = build_choices(path_zones, allow_unsure=False,
                                             resolution_workflow=team.resolution_workflow)
                visible_zones = {item["id"]: item for item in zone_choices.entries}
                path_zones = [zone for zone in path_zones if str(zone.id) in visible_zones]
                direct_outcome = (
                    {
                        "path": path,
                        **_preview_action(path, roster, resolution=team.resolution_workflow),
                        "recipient": _preview_recipient(roster, path),
                    }
                    if has_direct_outcome(path)
                    else None
                )
                rows: list[dict[str, Any]] = [
                    {
                        "zone": z,
                        "choice": visible_zones[str(z.id)],
                        **_preview_action(z, roster, resolution=team.resolution_workflow, path=path),
                        "recipient": _preview_recipient(roster, path, z),
                        # The "through the employee's eyes" simulator
                        # (intake_tree.html) renders the modal mockup PER
                        # DOMAIN — a single-element list for the
                        # `_request_modal_mockup.html` partial (the same
                        # `zones=` shape as `entry.mirror_zones` below, just
                        # for one domain).
                        "zone_list": [z],
                        "departments": list(z.children.all()),
                    }
                    for z in path_zones
                ]
                for row in rows:
                    department_choices = build_modal_choices(
                        {"id": department.id, "label": department.name} for department in row["departments"]
                    )
                    row["department_choices"] = department_choices
                    row["department_recipients"] = [
                        (department.pk, _preview_recipient(roster, path, row["zone"], department))
                        for department in row["departments"][:len(department_choices.entries)]
                    ]
                wizard_paths.append(
                    {
                        "path": path,
                        "rows": rows,
                        "direct_outcome": direct_outcome,
                        "choices": zone_choices,
                        "choice": by_id[str(path.id)],
                        "modal_title": plain_text(path.name, MAX_MODAL_TITLE_LENGTH),
                        "blocked": (has_direct_outcome(path) and bool(path_zones)) or (
                            not has_direct_outcome(path) and not path_zones
                        ),
                        "blocked_reason": (
                            _("This request type has both a direct outcome and domains "
                              "set at the same time. Ask the admin to keep only one.")
                            if has_direct_outcome(path) and path_zones else
                            _("This path has no domains yet. Contact your administrator.")
                        ),
                        "mirror_zones": [
                            z for z in path_zones if z.outcome_type == ZoneOutcomeType.MIRROR
                        ],
                    }
                )
        else:
            zones = list(
                team.zones.filter(is_active=True, parent__isnull=True).order_by("sort_order", "name")
            )

            choices = build_zone_choices(zones)
            zones = zones[:len(choices.entries)]
            zone_recipients = [(zone.pk, _preview_recipient(roster, zone=zone)) for zone in zones]

    return {
        "zones": zones,
        "zone_recipients": zone_recipients,
        "default_recipient": _preview_recipient(roster),
        "has_paths": has_paths,
        "wizard_paths": wizard_paths,
        "choices": choices,
    }


def form_preview_view(request: HttpRequest) -> HttpResponse:
    """This page was folded into the intake tree as the "Through the
    employee's eyes" tab (`intake_tree_view`, `?tab=preview`) — keeping the
    builder and the preview on one page rather than splitting them. This
    URL/reverse (`admin:form_preview`) stays as a redirect for old bookmarks
    and links; the homepage link was renamed and points straight at the new
    address, so the redirect only matters for direct hits on the old URL."""
    team_id = request.GET.get("team", "").strip()
    target = reverse("admin:intake_tree") + "?tab=preview"
    if team_id:
        target += f"&team={team_id}"
    return redirect(target)


_TreeChoices = dict[str, list[tuple[Any, str]]]


def _prepare_tree_forms(row: dict[str, Any], prefix: str, choices: _TreeChoices | None) -> None:
    for name, form in row.items():
        if not isinstance(form, forms.BaseForm):
            continue
        form.auto_id = f"{prefix}-{name}-%s"
        if choices is None or form.is_bound:
            continue
        # The two menus have identical labels and scope across this team's
        # unbound outcome forms. Never share data between requests or POSTs.
        for key in ("template", "duty_calendar"):
            field = form.fields.get(key)
            if not isinstance(field, forms.ModelChoiceField) or field.queryset is None:
                continue
            if key not in choices:
                field.queryset = field.queryset.select_related("team")
                choices[key] = [choice for choice in field.iterator(field)]
            field.widget.choices = choices[key]


def _flag_hidden_choices(rows: list[dict[str, Any]], key: str) -> None:
    if len(rows) <= MAX_STATIC_SELECT_OPTIONS:
        return
    active = [row for row in rows if row[key].is_active]
    for row in active[MAX_STATIC_SELECT_OPTIONS:]:
        row["problems"].append(_(
            "Slack only shows the first %(limit)s active options here. Move this option up or disable another."
        ) % {"limit": MAX_STATIC_SELECT_OPTIONS})


def _zone_row(
    zone: Zone,
    *,
    team: Team | None = None,
    choices: _TreeChoices | None = None,
    include_attach_forms: bool = False,
    children: list[Zone] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "zone": zone,
        "problems": outcome_problems(zone),
        "rename_form": ZoneRenameForm(instance=zone),
    }
    if zone.template_id is not None:
        # "✎ text" right in the domain context, where the template is
        # already shown (`it-zone__meta`) — not only through the "Team
        # templates" block / full form.
        row["template_edit_form"] = IntakeTemplateEditForm(instance=zone.template)
    if team is not None:
        row["outcome_form"] = ZoneOutcomeEditForm(instance=zone, team=team)
        # Attach forms are only needed for orphan zones (without
        # `intake_path`) — other rows don't show them in the template, so we
        # don't build them for nothing.
        if include_attach_forms:
            row["attach_form"] = ZoneAttachExistingPathForm(team=team)
            row["new_path_form"] = OrphanZoneNewPathForm()
    # "domain → departments" is only for top-level domains (the caller
    # doesn't pass `children` for already-nested department rows — depth is
    # exactly 1, a department never has children of its own).
    if children is not None:
        row["departments"] = [_zone_row(c, team=team, choices=choices) for c in children]
        _flag_hidden_choices(row["departments"], "zone")
        row["add_department_form"] = ZoneDepartmentCreateForm()
        # MIRROR-only guard visible in the UI: "+ add department" is hidden
        # if the domain isn't "create a request" — Zone.clean() still
        # catches this on save, here we just avoid offering a dead-end action.
        row["departments_allowed"] = zone.outcome_type == ZoneOutcomeType.MIRROR
    _prepare_tree_forms(row, f"zone-{zone.pk}", choices)
    return row


def _path_row(
    path: IntakePath,
    *,
    team: Team,
    zones: list[Zone],
    choices: _TreeChoices | None = None,
    children_by_parent: dict[int, list[Zone]] | None = None,
) -> dict[str, Any]:
    children_by_parent = children_by_parent or {}
    row: dict[str, Any] = {
        "path": path,
        "rows": [
            _zone_row(z, team=team, choices=choices, children=children_by_parent.get(z.id, []))
            for z in zones
        ],
        "exceeds_radio_limit": sum(1 for z in zones if z.is_active) > MAX_RADIO_OPTIONS,
        "add_zone_form": ZoneCreateForm(team=team),
        "rename_form": IntakePathRenameForm(instance=path),
        "problems": outcome_problems(path),
        "has_direct_outcome": has_direct_outcome(path),
        "outcome_form": IntakePathOutcomeForm(instance=path, team=team),
    }
    if has_direct_outcome(path) and any(z.is_active for z in zones):
        row["problems"].append(_(
            "Slack cannot open this type. Remove the direct action or disable its topics."
        ))
    _flag_hidden_choices(row["rows"], "zone")
    _prepare_tree_forms(row, f"path-{path.pk}", choices)
    return row


def intake_tree_view(request: HttpRequest, *, rejected: IntakePathCreateForm | None = None) -> HttpResponse:
    """Tree of "path → domain → what happens" for the selected team.

    Lets a non-technical lead understand the whole intake branching in about
    ten minutes by looking at a single page, without digging through
    documentation.

    Also flags paths/teams where the number of active options exceeds
    `MAX_RADIO_OPTIONS` — on those steps the wizard silently switches from
    radio_buttons to static_select (see `bolt/blocks/intake_wizard.py`), and
    the lead should be able to see that without reading code.

    This page started as a read-only report and became a working
    construction tool: every path/domain gets mini-forms for adding/changing
    the outcome and a one-click active toggle. The forms are built here (not
    in the template) mainly because `ZoneCreateForm`/`ZoneOutcomeEditForm`
    require `team` in the constructor (to scope the `template` queryset),
    and running that logic from the template would be awkward.
    """
    ctx = _common_context(request)
    team = ctx["selected_team"] or (ctx["teams"][0] if ctx["teams"] else None)

    if rejected is not None:
        # A redisplayed POST belongs to the scoped team checked in the add view.
        team = rejected._team
    active_tab = "preview" if rejected is None and request.GET.get("tab") == "preview" else "build"
    paths: list[dict[str, Any]] = []
    orphan_zones: list[dict[str, Any]] = []
    paths_exceed_radio_limit = False
    add_path_form = IntakePathQuickForm(auto_id="add-path-%s") if team is None else IntakePathCreateForm(
        team=team, auto_id="add-path-%s", initial={"routing_mode": "direct", "outcome_type": "mirror"},
    )
    if rejected is not None:
        rejected.auto_id = "add-path-%s"
        add_path_form = rejected
    if team is not None and active_tab == "build":
        choices: _TreeChoices = {}
        zones_by_path: dict[int, list[Zone]] = {}
        all_zones = list(
            team.zones.select_related("template", "duty_calendar").order_by(
                "sort_order", "name"
            )
        )
        children_by_parent: dict[int, list[Zone]] = {}
        for zone in all_zones:
            if zone.parent_id is not None:
                children_by_parent.setdefault(zone.parent_id, []).append(zone)

        for zone in all_zones:
            if zone.parent_id is not None:
                continue
            if zone.intake_path_id is None:
                orphan_zones.append(
                    _zone_row(
                        zone, team=team, choices=choices, include_attach_forms=True,
                        children=children_by_parent.get(zone.id, []),
                    )
                )
            else:
                zones_by_path.setdefault(zone.intake_path_id, []).append(zone)

        ordered_paths = list(
            team.intake_paths.select_related("template", "duty_calendar").order_by("sort_order", "name")
        )
        path_choices = build_choices(
            (p for p in ordered_paths if p.is_active), allow_unsure=team.resolution_workflow,
            resolution_workflow=team.resolution_workflow,
        )
        paths_exceed_radio_limit = path_choices.format == "static_select"
        ctx["path_limit_note"] = path_choices.limit_note.strip("_")
        ctx["role_suggestions"] = distinct_roles(team)

        for path in ordered_paths:
            zones = zones_by_path.get(path.id, [])
            paths.append(
                _path_row(path, team=team, zones=zones, choices=choices, children_by_parent=children_by_parent)
            )

        _flag_hidden_choices(paths, "path")

    is_empty = team is not None and not paths

    # "Team templates" — all templates for the team, each with its own
    # "✎ text" mini-form (`IntakeTemplateEditForm`) — not only the ones
    # currently attached to some domain (the domain card also shows the
    # ✎ form, `_zone_row`, but an orphaned/not-yet-attached template is only
    # visible here).
    team_templates: list[dict[str, Any]] = []
    if team is not None and active_tab == "build":
        team_templates = [
            {"template": t, "edit_form": IntakeTemplateEditForm(instance=t, auto_id=f"template-{t.pk}-%s")}
            for t in team.intake_templates.order_by("key")
        ]

    # The "Through the employee's eyes" tab — ?tab=preview shows the wizard
    # simulator instead of the tree builder (the preview never leaves the
    # schema page; `/admin/form-preview/` is now a redirect here, see
    # `form_preview_view`). `active_tab` is only "build"/"preview" — an
    # unknown value silently falls back to "build" (not a 404 — a typo in
    # the querystring shouldn't break the page).
    wizard_preview: dict[str, Any] | None = None
    wizard_preview_json: dict[str, Any] | None = None
    if active_tab == "preview":
        wizard_preview = _build_wizard_preview(team)
        wizard_preview_json = {
            "choices": wizard_preview["choices"].as_dict(),
            "resolution": bool(team and team.resolution_workflow),
            "paths": [
                {
                    "id": entry["path"].id,
                    "urgent": entry["path"].is_urgent_flow,
                    "title": entry["modal_title"],
                    "blocked": entry["blocked"],
                    "blockedReason": entry["blocked_reason"],
                    "choices": entry["choices"].as_dict(),
                    "directOutcome": (
                        {
                            "id": entry["path"].id,
                            "isForm": entry["direct_outcome"]["is_form"],
                        }
                        if entry["direct_outcome"] is not None
                        else None
                    ),
                    "zones": [
                        {"id": row["zone"].id, "isForm": row["is_form"]}
                        for row in entry["rows"]
                    ],
                }
                for entry in wizard_preview["wizard_paths"]
            ],
        }

    ctx.update(
        {
            "title": _("Request routing"),
            "preview_team": team,
            "paths": paths,
            "orphan_zones": orphan_zones,
            "paths_exceed_radio_limit": paths_exceed_radio_limit,
            "add_path_form": add_path_form,
            "is_empty": is_empty,
            "team_templates": team_templates,
            "active_tab": active_tab,
            "wizard_preview": wizard_preview,
            "wizard_preview_json": wizard_preview_json,
            "wizard_preview_unsure_label": _("The team will choose the right topic"),
        }
    )
    return render(request, "admin/analytics/intake_tree.html", ctx)


class _TreeFormRollback(Exception):
    """Roll back a failed routing edit without losing bound form errors."""


class IntakePathQuickForm(forms.ModelForm):
    """Mini-form "+ add request type".

    `team` and `sort_order` are not form fields — the calling view sets them
    (see `intake_tree_add_path_view`): `sort_order` is always "append to the
    end of the list" (ordering is via the ↕ arrows), `team` comes from POST,
    validated against `analytics.scoped_teams`.
    """

    class Meta:
        model = IntakePath
        fields = ("name", "description", "is_urgent_flow")
        widgets = {
            "name": forms.TextInput(attrs={
                "placeholder": gettext_lazy("e.g. «Question / consultation», «Report a problem»"),
            }),
        }


class _ZoneOutcomeFormBase(forms.ModelForm):

    new_template_text = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={
            "rows": 3,
            "placeholder": gettext_lazy("e.g. Look here: {channel_link}"),
        }),
        label=gettext_lazy("…or create a new template"),
        # The template text example now lives in the placeholder above; this
        # only covers what an example can't show (key auto-generation, the
        # list of valid placeholders).
        help_text=gettext_lazy(

                "Creates a reply template with a key based on the topic name. Supported variables: "
                "{duty_mention}, {channel_link}, {user}."
        ),
    )

    def __init__(self, *args: Any, team: Team, user: Any = None, **kwargs: Any) -> None:
        self._team = team
        self._user = user
        super().__init__(*args, **kwargs)
        self.fields["duty_role"].widget.attrs["list"] = "team-duty-roles"
        self.fields["duty_role"].help_text = _(
            "Choose a role or enter a new one, then assign a person under Duty schedule. "
            "Requests use default if you leave this blank. Notifying a duty officer requires a role."
        )
        template_field = cast(forms.ModelChoiceField, self.fields["template"])
        template_field.queryset = IntakeTemplate.objects.filter(team=team)
        template_field.required = False
        template_field.empty_label = _("— pick an existing template —")
        # "Domain's calendar fallback" — same team scoping as `template`
        # above (`Zone.clean()` remains the single source of validation
        # truth; this is just the dropdown's queryset).
        if "duty_calendar" in self.fields:
            calendar_field = cast(forms.ModelChoiceField, self.fields["duty_calendar"])
            calendar_field.queryset = DutyCalendar.objects.filter(team=team)
            calendar_field.required = False
            calendar_field.empty_label = _("— use the team's default calendar —")

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or self.cleaned_data
        if self.errors:
            return cleaned
        target = cleaned.get("target_channel_id") or ""
        if (cleaned.get("outcome_type") == ZoneOutcomeType.STUB_LINK
                and target and "target_channel_id" in self.changed_data
                and not valid_channel_target(target, allow_legacy=False)):
            self.add_error("target_channel_id", _(
                "Enter a Slack channel ID such as C0123ABCDEF. Put web links in the reply text."
            ))
            return cleaned
        new_text = (cleaned.get("new_template_text") or "").strip()
        existing = cleaned.get("template")
        if new_text and existing:
            raise ValidationError(
                _("Pick an existing template OR fill in a new one below — not both.")
            )
        if new_text:
            if self._user is None or not self._user.has_perm("core.add_intaketemplate"):
                raise ValidationError(
                    _("You do not have permission to create reply templates.")
                )
            validate_template_placeholders(new_text)
            base_name = cleaned.get("name") or self.instance.name or "outcome"
            template = IntakeTemplate(
                team=self._team,
                key=_unique_template_key(self._team, base_name),
                text=new_text,
            )
            template.full_clean()
            template.save()
            cleaned["template"] = template
        return cleaned

    def _post_clean(self) -> None:
        # Django omits invalid fields when building the instance. Validating
        # that incomplete link would show a second error for the same input.
        if "target_channel_id" not in self.errors:
            super()._post_clean()  # type: ignore[misc]  # This ModelForm hook is absent from django-stubs.


class ZoneCreateForm(_ZoneOutcomeFormBase):
    class Meta:
        model = Zone
        fields = (
            "name",
            "description",
            "outcome_type",
            "target_channel_id",
            "duty_role",
            "duty_calendar",
            "template",
        )


class ZoneDepartmentCreateForm(forms.ModelForm):
    """"+ add department": a child domain — only name and duty role, the
    rest (outcome/channel/template) is already set by the domain and the
    department inherits it through `resolve_outcome`, so it's not
    duplicated in this form. The MIRROR guard (parent must be MIRROR) and
    the depth-1 invariant are checked by `Zone.clean()` (single source of
    validation truth), not repeated here.
    """

    class Meta:
        model = Zone
        fields = ("name", "duty_role")
        widgets = {
            "duty_role": forms.TextInput(attrs={
                "list": "team-duty-roles", "placeholder": gettext_lazy("e.g. «mail_lead», «social_lead»"),
            }),
        }


class ZoneOutcomeEditForm(_ZoneOutcomeFormBase):
    """«⇄ change outcome» — the same form as creation, without `name`
    (changes only `outcome_type` and related fields of a single domain)."""

    class Meta:
        model = Zone
        fields = ("outcome_type", "target_channel_id", "duty_role", "duty_calendar", "template")


class IntakePathOutcomeForm(_ZoneOutcomeFormBase):
    class Meta:
        model = IntakePath
        fields = ("outcome_type", "target_channel_id", "duty_role", "duty_calendar", "template")


class IntakePathCreateForm(IntakePathOutcomeForm):
    """Validate the type and its final action before either row can be committed."""

    routing_mode = forms.ChoiceField(
        label=gettext_lazy("After choosing this request type"),
        choices=(("direct", gettext_lazy("Perform an action immediately")),
                 ("topics", gettext_lazy("Offer topics to choose from"))),
    )

    class Meta:
        model = IntakePath
        fields = IntakePathQuickForm.Meta.fields + IntakePathOutcomeForm.Meta.fields
        widgets = IntakePathQuickForm.Meta.widgets

    def __init__(self, *args: Any, team: Team, **kwargs: Any) -> None:
        kwargs.setdefault("instance", IntakePath(team=team))
        super().__init__(*args, team=team, **kwargs)
        self.order_fields(["name", "description", "is_urgent_flow", "routing_mode", "outcome_type",
                           "target_channel_id", "duty_role", "duty_calendar", "template", "new_template_text"])
        self.fields["outcome_type"].required = False
        self.fields["outcome_type"].label = _("Bot action")
        self.fields["outcome_type"].help_text = ""
        self.fields["is_urgent_flow"].help_text = _("The employee can change urgency in the request form.")

    def clean_name(self) -> str:
        name = self.cleaned_data["name"]
        if IntakePath.objects.filter(team=self._team, name=name).exists():
            raise ValidationError(_("This team already has a request type with that name. Choose another name."))
        return name

    def clean(self) -> dict[str, Any]:
        # Clear action-only data before the inherited clean can create a reply template.
        if self.cleaned_data.get("routing_mode") == "topics":
            for field in ("outcome_type", "target_channel_id", "duty_role", "new_template_text"):
                self.cleaned_data[field] = ""
            self.cleaned_data["template"] = None
            self.cleaned_data["duty_calendar"] = None
        elif self.cleaned_data.get("routing_mode") == "direct" and not self.cleaned_data.get("outcome_type"):
            self.add_error("outcome_type", _("Choose a bot action."))
        return super().clean()


class IntakePathRenameForm(forms.ModelForm):

    class Meta:
        model = IntakePath
        fields = ("name", "description")


class ZoneRenameForm(forms.ModelForm):

    class Meta:
        model = Zone
        fields = ("name", "description")


class IntakeTemplateEditForm(forms.ModelForm):
    """«✎ text» — editing the text of an already-existing template right
    where it's shown (domain card / "Team templates" block). Only `text` —
    `key` is technical and not user-facing (see
    `IntakeTemplate.key.help_text`), renaming the key isn't needed."""

    class Meta:
        model = IntakeTemplate
        fields = ("text",)
        widgets = {
            "text": forms.Textarea(attrs={"rows": 3}),
        }


class ZoneAttachExistingPathForm(forms.Form):
    """«attach to type…» for orphan zones — picking an already-existing
    `IntakePath` of the same team."""

    intake_path = forms.ModelChoiceField(
        queryset=IntakePath.objects.none(),
        label=gettext_lazy("Request type"),
    )

    def __init__(self, *args: Any, team: Team, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        path_field = cast(forms.ModelChoiceField, self.fields["intake_path"])
        path_field.queryset = team.intake_paths.order_by("sort_order", "name")


class OrphanZoneNewPathForm(forms.ModelForm):
    """«create a new type and attach» for orphan zones — a minimal form,
    only `name` (unlike the full `IntakePathQuickForm`); `team`/`sort_order`
    are set by the calling view, like the other quick-forms in this module."""

    class Meta:
        model = IntakePath
        fields = ("name",)
        widgets = {
            "name": forms.TextInput(attrs={
                "placeholder": gettext_lazy("e.g. «Question / consultation», «Report a problem»"),
            }),
        }


# A "Priority" domain named in Russian was rejected with "needs Latin
# characters" — `slugify(allow_unicode=False)` on a purely Cyrillic string
# produces an empty key. Fix: transliterate RU→lat before `slugify()`,
# rather than requiring Latin script. A simple char-by-char table, no new
# dependencies; used only here and in `_unique_template_key` (same root
# cause for inline outcome templates).
_RU_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _transliterate(text: str) -> str:
    return "".join(_RU_TRANSLIT.get(ch.lower(), ch) for ch in text)


def _unique_template_key(team: Team, base_name: str) -> str:
    base = slugify(_transliterate(base_name), allow_unicode=False) or "outcome"
    key = base
    n = 2
    while IntakeTemplate.objects.filter(team=team, key=key).exists():
        key = f"{base}-{n}"
        n += 1
    return key


def _form_errors_text(form: forms.BaseForm) -> str:
    parts: list[str] = []
    for field, errs in form.errors.items():
        for e in errs:
            label = form.fields[field].label if field in form.fields else None
            parts.append(f"{label}: {e}" if label else str(e))
    return " ".join(parts)


def _validation_error_text(exc: ValidationError) -> str:
    message_dict = getattr(exc, "message_dict", None)
    if message_dict:
        parts: list[str] = []
        for field, msgs in message_dict.items():
            for m in msgs:
                parts.append(m if field == "__all__" else f"{field}: {m}")
        return " ".join(parts)
    return " ".join(exc.messages)


def _next_sort_order(queryset: QuerySet[Any]) -> int:
    """Next `sort_order` at the end of the list — new constructor rows don't
    reshuffle what the lead has already arranged by hand (ordering via the
    ↕ arrows is a separate concern)."""
    current_max = queryset.aggregate(_max=Max("sort_order"))["_max"]
    return (current_max or 0) + 1


def _move_item(
    queryset: QuerySet[Any], obj_pk: int, direction: str, *, tiebreak: str = "name"
) -> bool:
    """Exchange positions with a neighboring row."""
    ordered = list(queryset.order_by("sort_order", tiebreak))
    idx = next((i for i, o in enumerate(ordered) if o.pk == obj_pk), None)
    if idx is None:
        return False
    neighbor_idx = idx - 1 if direction == "up" else idx + 1
    if neighbor_idx < 0 or neighbor_idx >= len(ordered):
        return False
    ordered[idx], ordered[neighbor_idx] = ordered[neighbor_idx], ordered[idx]
    for position, item in enumerate(ordered):
        if item.sort_order != position:
            item.sort_order = position
            item.save(update_fields=["sort_order"])
    return True


def _tree_redirect(team_id: int, anchor: str = "") -> HttpResponse:
    url = reverse("admin:intake_tree") + f"?team={team_id}"
    if anchor:
        url += f"#{anchor}"
    return redirect(url)


def _int_or_404(raw: str | None) -> int:
    value = positive_id(raw)
    if value is None:
        raise Http404
    return value


@require_http_methods(["POST"])
@require_model_perm("core.add_intakepath")
def intake_tree_add_path_view(request: HttpRequest) -> HttpResponse:
    team = get_object_or_404(
        analytics.scoped_teams(request.user), id=_int_or_404(request.POST.get("team"))
    )
    form = (
        IntakePathCreateForm(request.POST, team=team, user=request.user)
        if "routing_mode" in request.POST else IntakePathQuickForm(request.POST)
    )
    try:
        with transaction.atomic():
            if not form.is_valid():
                raise _TreeFormRollback
            path = form.save(commit=False)
            path.team = team
            path.sort_order = _next_sort_order(IntakePath.objects.filter(team=team))
            path.full_clean()
            path.save()
    except _TreeFormRollback:
        if isinstance(form, IntakePathCreateForm) and request.POST.get("show_errors") == "inline":
            return intake_tree_view(request, rejected=form)
        messages.error(
            request, _("Could not create the request type: %(errors)s") % {"errors": _form_errors_text(form)},
        )
        return _tree_redirect(team.id)
    except (ValidationError, IntegrityError) as exc:
        error = _validation_error_text(exc) if isinstance(exc, ValidationError) else _("This name is already in use.")
        if isinstance(form, IntakePathCreateForm) and request.POST.get("show_errors") == "inline":
            form.add_error(None, error)
            return intake_tree_view(request, rejected=form)
        messages.error(
            request, _("Could not create the request type «%(name)s»: %(error)s")
            % {"name": request.POST.get("name", ""), "error": error},
        )
        return _tree_redirect(team.id)
    messages.success(
        request, _("Request type «%(name)s» created.") % {"name": path.name}
    )
    return _tree_redirect(team.id, anchor=f"path-{path.pk}")


@require_http_methods(["GET"])
def intake_tree_confirm_deactivate_path_view(
    request: HttpRequest, path_id: int
) -> HttpResponse:
    """Confirmation page before deactivating a request type that still has
    active domains: deactivating the type hides not only the type itself
    from the wizard, but all its domains at once — the lead must knowingly
    confirm this with an "I understand" checkbox (native `required`, no
    JS)."""
    path = get_object_or_404(
        IntakePath.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=path_id,
    )
    active_zone_count = Zone.objects.filter(intake_path=path, is_active=True).count()
    ctx = {
        "title": _("Confirm deactivation"),
        "path": path,
        "active_zone_count": active_zone_count,
        **admin.site.each_context(request),
    }
    return render(request, "admin/analytics/intake_tree_confirm_deactivate.html", ctx)


@require_http_methods(["POST"])
@require_model_perm("core.change_intakepath")
def intake_tree_toggle_path_view(request: HttpRequest, path_id: int) -> HttpResponse:
    path = get_object_or_404(
        IntakePath.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=path_id,
    )
    if path.is_active:
        # Deactivating a type also hides its domains from the wizard — if
        # any of them are active, first redirect to the confirmation page
        # (see `intake_tree_confirm_deactivate_path_view` above), which on
        # confirmation sets `confirm=1` on the POST back here. With no
        # active domains there's nothing to confirm — only the type itself
        # gets deactivated, nothing extra is hidden.
        active_zone_count = Zone.objects.filter(
            intake_path=path, is_active=True
        ).count()
        if active_zone_count and request.POST.get("confirm") != "1":
            return redirect(
                reverse("admin:intake_tree_confirm_deactivate_path", args=[path.pk])
            )
    path.is_active = not path.is_active
    try:
        path.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not change «%(name)s»: %(error)s")
            % {"name": path.name, "error": _validation_error_text(exc)},
        )
        return _tree_redirect(path.team_id, anchor=f"path-{path.pk}")
    path.save(update_fields=["is_active"])
    if path.is_active:
        messages.success(
            request, _("Request type «%(name)s» is now active.") % {"name": path.name}
        )
    else:
        messages.success(
            request,
            _("Request type «%(name)s» is now inactive.") % {"name": path.name},
        )
    return _tree_redirect(path.team_id, anchor=f"path-{path.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.change_intakepath")
def intake_tree_toggle_urgent_flow_view(request: HttpRequest, path_id: int) -> HttpResponse:
    path = get_object_or_404(
        IntakePath.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=path_id,
    )
    path.is_urgent_flow = not path.is_urgent_flow
    path.save(update_fields=["is_urgent_flow"])
    if path.is_urgent_flow:
        messages.success(
            request,
            _("«%(name)s» now selects urgent by default.") % {"name": path.name},
        )
    else:
        messages.success(
            request,
            _("«%(name)s» no longer selects urgent by default.")
            % {"name": path.name},
        )
    return _tree_redirect(path.team_id, anchor=f"path-{path.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.add_zone", "core.add_intaketemplate")
def intake_tree_add_zone_view(request: HttpRequest, path_id: int) -> HttpResponse:
    path = get_object_or_404(
        IntakePath.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=path_id,
    )
    team = path.team
    zone: Zone | None = None
    error_text: str | None = None
    try:
        with transaction.atomic():
            form = ZoneCreateForm(request.POST, team=team, user=request.user)
            if not form.is_valid():
                error_text = _form_errors_text(form)
                raise _TreeFormRollback()
            zone = form.save(commit=False)
            zone.team = team
            zone.intake_path = path
            zone.sort_order = _next_sort_order(
                Zone.objects.filter(team=team, intake_path=path)
            )
            try:
                zone.full_clean()
            except ValidationError as exc:
                error_text = _validation_error_text(exc)
                raise _TreeFormRollback() from exc
            zone.save()
    except _TreeFormRollback:
        pass

    if error_text is not None:
        messages.error(
            request,
            _("Could not add a topic to «%(path)s»: %(error)s")
            % {"path": path.name, "error": error_text},
        )
        return _tree_redirect(team.id, anchor=f"path-{path.pk}")
    assert zone is not None
    messages.success(
        request,
        _("Topic «%(name)s» added to «%(path)s».")
        % {"name": zone.name, "path": path.name},
    )
    return _tree_redirect(team.id, anchor=f"zone-{zone.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.add_zone")
def intake_tree_add_department_view(request: HttpRequest, zone_id: int) -> HttpResponse:
    """"+ add department": a child `Zone` under a domain — a thin wrapper in
    the style of `intake_tree_add_zone_view` (no inline template creation
    inside the form, so no `_TreeFormRollback`/`transaction.atomic()` needed
    — `ZoneDepartmentCreateForm` doesn't write to the DB before `.save()`).
    `Zone.clean()` remains the single source of truth for the MIRROR guard
    and the depth-1 invariant — not duplicated here.
    """
    domain = get_object_or_404(
        Zone.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=zone_id,
    )
    team = domain.team
    department: Zone | None = None
    error_text: str | None = None
    form = ZoneDepartmentCreateForm(request.POST)
    if not form.is_valid():
        error_text = _form_errors_text(form)
    else:
        department = form.save(commit=False)
        department.team = team
        department.intake_path = domain.intake_path
        department.parent = domain
        department.sort_order = _next_sort_order(domain.children.all())
        try:
            department.full_clean()
        except ValidationError as exc:
            error_text = _validation_error_text(exc)
            department = None

    if error_text is not None:
        messages.error(
            request,
            _("Could not add the department to «%(name)s»: %(error)s")
            % {"name": domain.name, "error": error_text},
        )
        return _tree_redirect(team.id, anchor=f"zone-{domain.pk}")
    assert department is not None
    department.save()
    messages.success(
        request,
        _("Department «%(name)s» added to «%(domain)s».")
        % {"name": department.name, "domain": domain.name},
    )
    return _tree_redirect(team.id, anchor=f"zone-{domain.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.change_zone")
def intake_tree_toggle_zone_view(request: HttpRequest, zone_id: int) -> HttpResponse:
    zone = get_object_or_404(
        Zone.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=zone_id,
    )
    zone.is_active = not zone.is_active
    try:
        zone.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not change «%(name)s»: %(error)s")
            % {"name": zone.name, "error": _validation_error_text(exc)},
        )
        return _tree_redirect(zone.team_id, anchor=f"zone-{zone.pk}")
    zone.save(update_fields=["is_active"])
    if zone.is_active:
        messages.success(
            request, _("Topic «%(name)s» enabled.") % {"name": zone.name}
        )
    else:
        messages.success(
            request, _("Topic «%(name)s» disabled.") % {"name": zone.name}
        )
    return _tree_redirect(zone.team_id, anchor=f"zone-{zone.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.change_zone", "core.add_intaketemplate")
def intake_tree_edit_zone_outcome_view(request: HttpRequest, zone_id: int) -> HttpResponse:
    zone = get_object_or_404(
        Zone.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=zone_id,
    )
    team = zone.team
    error_text: str | None = None
    try:
        with transaction.atomic():
            form = ZoneOutcomeEditForm(request.POST, instance=zone, team=team, user=request.user)
            if not form.is_valid():
                error_text = _form_errors_text(form)
                raise _TreeFormRollback()
            updated = form.save(commit=False)
            try:
                updated.full_clean()
            except ValidationError as exc:
                error_text = _validation_error_text(exc)
                raise _TreeFormRollback() from exc
            updated.save()
    except _TreeFormRollback:
        pass

    if error_text is not None:
        messages.error(
            request,
            _("Could not save the bot action for «%(name)s»: %(error)s")
            % {"name": zone.name, "error": error_text},
        )
        return _tree_redirect(team.id, anchor=f"zone-{zone.pk}")
    messages.success(
        request, _("Bot action for «%(name)s» saved.") % {"name": zone.name}
    )
    return _tree_redirect(team.id, anchor=f"zone-{zone.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.change_intakepath", "core.add_intaketemplate")
def intake_tree_edit_path_outcome_view(request: HttpRequest, path_id: int) -> HttpResponse:
    path = get_object_or_404(
        IntakePath.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=path_id,
    )
    team = path.team
    error_text: str | None = None
    try:
        with transaction.atomic():
            form = IntakePathOutcomeForm(
                request.POST, instance=path, team=team, user=request.user
            )
            if not form.is_valid():
                error_text = _form_errors_text(form)
                raise _TreeFormRollback()
            updated = form.save(commit=False)
            try:
                updated.full_clean()
            except ValidationError as exc:
                error_text = _validation_error_text(exc)
                raise _TreeFormRollback() from exc
            updated.save()
    except _TreeFormRollback:
        pass

    if error_text is not None:
        messages.error(
            request,
            _("Could not save the bot action for «%(name)s»: %(error)s")
            % {"name": path.name, "error": error_text},
        )
        return _tree_redirect(team.id, anchor=f"path-{path.pk}")
    messages.success(
        request, _("Bot action for «%(name)s» saved.") % {"name": path.name}
    )
    return _tree_redirect(team.id, anchor=f"path-{path.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.change_intakepath")
def intake_tree_move_path_view(
    request: HttpRequest, path_id: int, direction: str
) -> HttpResponse:
    if direction not in ("up", "down"):
        raise Http404
    path = get_object_or_404(
        IntakePath.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=path_id,
    )
    moved = _move_item(
        IntakePath.objects.filter(team_id=path.team_id), path.pk, direction
    )
    if not moved:
        messages.info(
            request,
            _("«%(name)s» is already at the edge — nothing to move.")
            % {"name": path.name},
        )
    return _tree_redirect(path.team_id, anchor=f"path-{path.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.change_zone")
def intake_tree_move_zone_view(
    request: HttpRequest, zone_id: int, direction: str
) -> HttpResponse:
    if direction not in ("up", "down"):
        raise Http404
    zone = get_object_or_404(
        Zone.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=zone_id,
    )
    moved = _move_item(
        Zone.objects.filter(team_id=zone.team_id, intake_path_id=zone.intake_path_id),
        zone.pk,
        direction,
    )
    if not moved:
        messages.info(
            request,
            _("«%(name)s» is already at the edge — nothing to move.")
            % {"name": zone.name},
        )
    return _tree_redirect(zone.team_id, anchor=f"zone-{zone.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.change_intakepath")
def intake_tree_rename_path_view(request: HttpRequest, path_id: int) -> HttpResponse:
    path = get_object_or_404(
        IntakePath.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=path_id,
    )
    form = IntakePathRenameForm(request.POST, instance=path)
    if not form.is_valid():
        messages.error(
            request,
            _("Could not rename «%(name)s»: %(errors)s")
            % {"name": path.name, "errors": _form_errors_text(form)},
        )
        return _tree_redirect(path.team_id, anchor=f"path-{path.pk}")
    updated = form.save(commit=False)
    try:
        updated.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not rename «%(name)s»: %(error)s")
            % {"name": path.name, "error": _validation_error_text(exc)},
        )
        return _tree_redirect(path.team_id, anchor=f"path-{path.pk}")
    updated.save()
    messages.success(
        request, _("Request type renamed to «%(name)s».") % {"name": updated.name}
    )
    return _tree_redirect(updated.team_id, anchor=f"path-{updated.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.change_zone")
def intake_tree_rename_zone_view(request: HttpRequest, zone_id: int) -> HttpResponse:
    zone = get_object_or_404(
        Zone.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=zone_id,
    )
    form = ZoneRenameForm(request.POST, instance=zone)
    if not form.is_valid():
        messages.error(
            request,
            _("Could not rename «%(name)s»: %(errors)s")
            % {"name": zone.name, "errors": _form_errors_text(form)},
        )
        return _tree_redirect(zone.team_id, anchor=f"zone-{zone.pk}")
    updated = form.save(commit=False)
    try:
        updated.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not rename «%(name)s»: %(error)s")
            % {"name": zone.name, "error": _validation_error_text(exc)},
        )
        return _tree_redirect(zone.team_id, anchor=f"zone-{zone.pk}")
    updated.save()
    messages.success(
        request, _("Topic renamed to «%(name)s».") % {"name": updated.name}
    )
    return _tree_redirect(updated.team_id, anchor=f"zone-{updated.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.change_intaketemplate")
def intake_tree_edit_template_view(request: HttpRequest, template_id: int) -> HttpResponse:
    """«✎ text»: editing the text of an existing outcome template right from
    the request schema page — in the domain context (domain card,
    `_zone_row`) and in the "Team templates" block (all templates, not only
    ones currently attached to a domain). Editing, not creation — creation
    already exists in the outcome mini-form (`new_template_text`,
    `_ZoneOutcomeFormBase`)."""
    template = get_object_or_404(
        IntakeTemplate.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=template_id,
    )
    form = IntakeTemplateEditForm(request.POST, instance=template)
    if not form.is_valid():
        messages.error(
            request,
            _("Could not save the template «%(key)s»: %(errors)s")
            % {"key": template.key, "errors": _form_errors_text(form)},
        )
        return _tree_redirect(template.team_id, anchor=f"template-{template.pk}")
    updated = form.save(commit=False)
    try:
        updated.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not save the template «%(key)s»: %(error)s")
            % {"key": template.key, "error": _validation_error_text(exc)},
        )
        return _tree_redirect(template.team_id, anchor=f"template-{template.pk}")
    updated.save()
    messages.success(
        request, _("Template «%(key)s» saved.") % {"key": updated.key}
    )
    return _tree_redirect(updated.team_id, anchor=f"template-{updated.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.change_zone")
def intake_tree_attach_zone_view(request: HttpRequest, zone_id: int) -> HttpResponse:
    """«attach to type…» for an orphan zone. Legacy orphans are a legitimate
    state for old teams (single-level flow predating the constructor); this
    action is optional, just a quick path for those who want to move a
    domain under the wizard."""
    zone = get_object_or_404(
        Zone.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=zone_id,
    )
    team = zone.team
    form = ZoneAttachExistingPathForm(request.POST, team=team)
    if not form.is_valid():
        messages.error(
            request,
            _("Could not attach «%(name)s»: %(errors)s")
            % {"name": zone.name, "errors": _form_errors_text(form)},
        )
        return _tree_redirect(team.id, anchor=f"zone-{zone.pk}")
    path = form.cleaned_data["intake_path"]
    zone.intake_path = path
    zone.sort_order = _next_sort_order(Zone.objects.filter(team=team, intake_path=path))
    try:
        zone.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not attach «%(name)s»: %(error)s")
            % {"name": zone.name, "error": _validation_error_text(exc)},
        )
        return _tree_redirect(team.id, anchor=f"zone-{zone.pk}")
    zone.save(update_fields=["intake_path", "sort_order"])
    messages.success(
        request,
        _("Topic «%(zone)s» moved to «%(path)s».")
        % {"zone": zone.name, "path": path.name},
    )
    return _tree_redirect(team.id, anchor=f"zone-{zone.pk}")


@require_http_methods(["POST"])
@require_model_perm("core.add_intakepath", "core.change_zone")
def intake_tree_attach_zone_new_path_view(
    request: HttpRequest, zone_id: int
) -> HttpResponse:
    """«create a new type and attach» for an orphan zone — for when no
    suitable type exists yet."""
    zone = get_object_or_404(
        Zone.objects.filter(team__in=analytics.scoped_teams(request.user)),
        pk=zone_id,
    )
    team = zone.team
    form = OrphanZoneNewPathForm(request.POST)
    if not form.is_valid():
        messages.error(
            request,
            _("Could not create the request type: %(errors)s")
            % {"errors": _form_errors_text(form)},
        )
        return _tree_redirect(team.id, anchor=f"zone-{zone.pk}")
    path = form.save(commit=False)
    path.team = team
    path.sort_order = _next_sort_order(IntakePath.objects.filter(team=team))
    try:
        path.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not create the request type «%(name)s»: %(error)s")
            % {"name": path.name, "error": _validation_error_text(exc)},
        )
        return _tree_redirect(team.id, anchor=f"zone-{zone.pk}")
    path.save()
    zone.intake_path = path
    zone.sort_order = _next_sort_order(Zone.objects.filter(team=team, intake_path=path))
    try:
        zone.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not attach «%(name)s»: %(error)s")
            % {"name": zone.name, "error": _validation_error_text(exc)},
        )
        return _tree_redirect(team.id, anchor=f"zone-{zone.pk}")
    zone.save(update_fields=["intake_path", "sort_order"])
    messages.success(
        request,
        _("Request type «%(path)s» created with topic «%(zone)s».")
        % {"path": path.name, "zone": zone.name},
    )
    return _tree_redirect(team.id, anchor=f"path-{path.pk}")


class IntakeSchemaImportForm(forms.Form):
    team = forms.ModelChoiceField(queryset=Team.objects.none(), label=gettext_lazy("Team"))
    csv_file = forms.FileField(
        required=False,
        label=gettext_lazy("CSV file"),
    )
    pasted_text = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 8}),
        label=gettext_lazy("Or paste from a spreadsheet"),
        help_text=gettext_lazy("Tab- or «;»-separated pasted text is detected automatically."),
    )

    def __init__(self, *args: Any, teams_qs: QuerySet[Team], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        team_field = cast(forms.ModelChoiceField, self.fields["team"])
        team_field.queryset = teams_qs

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or self.cleaned_data
        if not cleaned.get("csv_file") and not (cleaned.get("pasted_text") or "").strip():
            raise ValidationError(_("Upload a CSV file or paste a table below."))
        return cleaned


def _read_upload_text(uploaded: Any) -> str:
    """Report a bad upload encoding as a form error."""
    raw = uploaded.read()
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(
                str(_("File is not valid UTF-8 text — check the file encoding."))
            ) from exc
    return raw


@require_http_methods(["GET", "POST"])
@require_model_perm(
    "core.add_intakepath",
    "core.change_intakepath",
    "core.add_zone",
    "core.change_zone",
    "core.add_intaketemplate",
    "core.change_intaketemplate",
)
def intake_schema_import_view(request: HttpRequest) -> HttpResponse:
    teams_qs = analytics.scoped_teams(request.user)
    stage = request.POST.get("stage") if request.method == "POST" else None

    report: IntakeImportReport | None = None
    preview_rows: list[ImportRow] | None = None
    raw_text = ""
    format_error: str | None = None
    applied = False
    selected_team = None
    if request.method == "GET" and request.GET.get("team"):
        selected_team = _resolve_team_filter(request, teams_qs)
    team_id: int | None = selected_team.pk if selected_team else None
    form = IntakeSchemaImportForm(teams_qs=teams_qs, initial={"team": team_id})

    if stage == "preview":
        upload_form = IntakeSchemaImportForm(request.POST, request.FILES, teams_qs=teams_qs)
        if upload_form.is_valid():
            team = upload_form.cleaned_data["team"]
            team_id = team.id
            csv_file = upload_form.cleaned_data.get("csv_file")
            try:
                raw_text = (
                    _read_upload_text(csv_file)
                    if csv_file
                    else upload_form.cleaned_data.get("pasted_text", "")
                )
                rows = parse_rows(raw_text)
            except (IntakeImportFormatError, ValueError) as exc:
                format_error = str(exc)
            else:
                if not rows:
                    format_error = str(
                        _("No data rows found — check the file or pasted text.")
                    )
                else:
                    report = apply_import(team, rows, dry_run=True)
                    preview_rows = rows
            form = IntakeSchemaImportForm(teams_qs=teams_qs, initial={"team": team.id})
        else:
            form = upload_form

    elif stage == "apply":
        team = get_object_or_404(teams_qs, id=_int_or_404(request.POST.get("team")))
        team_id = team.id
        raw_text = request.POST.get("raw_text", "")
        try:
            rows = parse_rows(raw_text)
        except IntakeImportFormatError as exc:
            format_error = str(exc)
            rows = []
        for row in rows:
            override = request.POST.get(f"outcome_{row.line}", "").strip()
            if override:
                row.outcome_type = override
        if rows and format_error is None:
            report = apply_import(team, rows, dry_run=False)
            if report.blocked:
                preview_rows = rows
            else:
                applied = True
                messages.success(
                    request,
                    _("Request routing imported for «%(team)s».") % {"team": team},
                )
        form = IntakeSchemaImportForm(teams_qs=teams_qs, initial={"team": team.id})

    ctx = {
        "title": _("Import request routing from a spreadsheet"),
        "form": form,
        "report": report,
        "preview_rows": preview_rows,
        "raw_text": "" if applied else raw_text,
        "team_id": team_id,
        "format_error": format_error,
        "applied": applied,
        "outcome_choices": ZoneOutcomeType.choices,
        "mapping_examples": [(phrase, slug.label) for phrase, slug in MAPPING_EXAMPLES],
        **admin.site.each_context(request),
    }
    return render(request, "admin/analytics/intake_schema_import.html", ctx)


@require_GET
def intake_schema_import_example_view(request: HttpRequest) -> HttpResponse:
    """"Download example" on the import page — 3 rows modeled after a real
    sample file, so the column format is recognizable."""
    resp = HttpResponse(EXAMPLE_CSV, content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="intake-schema-example.csv"'
    return resp


class ConfigImportForm(forms.Form):
    config_file = forms.FileField(required=False, label=gettext_lazy("Configuration JSON file"))
    raw_text = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 8}),
        label=gettext_lazy("Or paste the JSON directly"),
    )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or self.cleaned_data
        if not cleaned.get("config_file") and not (cleaned.get("raw_text") or "").strip():
            raise ValidationError(_("Upload a JSON file or paste it below."))
        return cleaned


@require_http_methods(["POST"])
def config_export_view(request: HttpRequest) -> HttpResponse:
    if not request.user.is_superuser:
        raise PermissionDenied
    payload = build_export_payload()
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    resp = HttpResponse(body, content_type="application/json; charset=utf-8")
    stamp = timezone.now().strftime("%Y%m%d-%H%M%S")
    resp["Content-Disposition"] = (
        f'attachment; filename="portal-for-slack-config-{stamp}.json"'
    )
    return resp


@require_http_methods(["GET", "POST"])
def config_import_view(request: HttpRequest) -> HttpResponse:
    if not request.user.is_superuser:
        raise PermissionDenied

    stage = request.POST.get("stage") if request.method == "POST" else None
    report: ConfigImportReport | None = None
    raw_text = ""
    format_error: str | None = None
    applied = False
    form = ConfigImportForm()

    if stage == "preview":
        upload_form = ConfigImportForm(request.POST, request.FILES)
        form = upload_form
        if upload_form.is_valid():
            config_file = upload_form.cleaned_data.get("config_file")
            try:
                raw_text = (
                    _read_upload_text(config_file)
                    if config_file
                    else upload_form.cleaned_data.get("raw_text", "")
                )
                form = ConfigImportForm({"raw_text": raw_text})
                parsed = parse_config_payload(raw_text)
            except (ConfigImportFormatError, ConfigSchemaVersionError, ValueError) as exc:
                format_error = str(exc)
            else:
                report = apply_config_import(parsed, dry_run=True)
        else:
            form = upload_form
            format_error = "; ".join(
                str(msg) for errs in upload_form.errors.values() for msg in errs
            ) or None

    elif stage == "apply":
        raw_text = request.POST.get("raw_text", "")
        form = ConfigImportForm({"raw_text": raw_text})
        try:
            parsed = parse_config_payload(raw_text)
        except (ConfigImportFormatError, ConfigSchemaVersionError) as exc:
            format_error = str(exc)
        else:
            report = apply_config_import(
                parsed, dry_run=False, confirmed_retention=request.POST.get("confirm_retention"),
            )
            if not report.blocked:
                applied = True
                messages.success(request, _("Configuration imported."))

    ctx = {
        "title": _("Import configuration from JSON"),
        "form": form,
        "report": report,
        "raw_text": "" if applied else raw_text,
        "format_error": format_error,
        "applied": applied,
        **admin.site.each_context(request),
    }
    return render(request, "admin/analytics/config_import.html", ctx)


@require_http_methods(["GET", "POST"])
def connectivity_check_view(request: HttpRequest, team_id: int) -> HttpResponse:
    team = get_object_or_404(analytics.scoped_teams(request.user), id=team_id)

    result = None
    if request.method == "POST":
        result = run_connectivity_check(team.internal_channel_id)

    ctx = {
        "title": _("Connection check"),
        "team": team,
        "result": result,
        **admin.site.each_context(request),
    }
    return render(request, "admin/analytics/connectivity_check.html", ctx)


class DutyRosterImportForm(forms.Form):
    team = forms.ModelChoiceField(queryset=Team.objects.none(), label=gettext_lazy("Team"))
    csv_file = forms.FileField(label=gettext_lazy("CSV file"))
    dry_run = forms.BooleanField(
        required=False,
        initial=True,
        label=gettext_lazy("Validate without saving"),
    )

    def __init__(self, *args: Any, teams_qs: QuerySet[Team], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        team_field = cast(forms.ModelChoiceField, self.fields["team"])
        team_field.queryset = teams_qs


@require_http_methods(["GET", "POST"])
@require_model_perm(
    "core.change_dutyrosterentry",
    "core.add_dutyrosterentry",
)
def duty_roster_import_view(request: HttpRequest) -> HttpResponse:
    teams_qs = analytics.scoped_teams(request.user)
    report = None
    if request.method == "POST":
        form = DutyRosterImportForm(request.POST, request.FILES, teams_qs=teams_qs)
        if form.is_valid():
            report = import_roster_csv(
                form.cleaned_data["team"],
                form.cleaned_data["csv_file"],
                dry_run=form.cleaned_data["dry_run"],
            )
    else:
        form = DutyRosterImportForm(teams_qs=teams_qs)

    ctx = {
        "title": _("Import duty schedule from CSV"),
        "form": form,
        "report": report,
        **admin.site.each_context(request),
    }
    return render(request, "admin/analytics/duty_roster_import.html", ctx)


class DutyRosterGcalSyncForm(forms.Form):
    team = forms.ModelChoiceField(queryset=Team.objects.none(), label=gettext_lazy("Team"))

    def __init__(self, *args: Any, teams_qs: QuerySet[Team], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        team_field = cast(forms.ModelChoiceField, self.fields["team"])
        team_field.queryset = teams_qs


@require_http_methods(["GET", "POST"])
@require_model_perm(
    "core.change_dutyrosterentry",
    "core.delete_dutyrosterentry",
    "core.add_dutymember",
)
def duty_roster_gcal_sync_view(request: HttpRequest) -> HttpResponse:
    teams_qs = analytics.scoped_teams(request.user)
    report = None
    if request.method == "POST":
        form = DutyRosterGcalSyncForm(request.POST, teams_qs=teams_qs)
        if form.is_valid():
            try:
                options = {"allow_empty": True} if request.POST.get("allow_empty") == "1" else {}
                report = sync_team_roster(form.cleaned_data["team"], **options)
            except IntegrityError:
                messages.error(
                    request,
                    _(
                        "Another synchronization is running. Try again after it finishes."
                    ),
                )
    else:
        form = DutyRosterGcalSyncForm(teams_qs=teams_qs)

    ctx = {
        "title": _("Sync duty schedule from Google Calendar"),
        "form": form,
        "report": _public_duty_sync_report(report) if report is not None else None,
        "days_ahead": DEFAULT_DAYS_AHEAD,
        **admin.site.each_context(request),
    }
    return render(request, "admin/analytics/duty_roster_gcal_sync.html", ctx)


class DutyRosterSheetSyncForm(forms.Form):
    team = forms.ModelChoiceField(queryset=Team.objects.none(), label=gettext_lazy("Team"))

    def __init__(self, *args: Any, teams_qs: QuerySet[Team], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        team_field = cast(forms.ModelChoiceField, self.fields["team"])
        team_field.queryset = teams_qs


@require_http_methods(["GET", "POST"])
@require_model_perm(
    "core.change_dutyrosterentry",
    "core.delete_dutyrosterentry",
    "core.add_dutymember",
)
def duty_roster_sheet_sync_view(request: HttpRequest) -> HttpResponse:
    teams_qs = analytics.scoped_teams(request.user)
    report = None
    if request.method == "POST":
        form = DutyRosterSheetSyncForm(request.POST, teams_qs=teams_qs)
        if form.is_valid():
            team = form.cleaned_data["team"]
            if not team.duty_sheet_url:
                messages.error(
                    request,
                    _(
                        "Add a Google Sheets duty schedule link in the team settings first."
                    ),
                )
            else:
                try:
                    options = {"allow_empty": True} if request.POST.get("allow_empty") == "1" else {}
                    report = sync_team_sheet(team, **options)
                except IntegrityError:
                    messages.error(
                        request,
                        _(
                            "Another synchronization is running. Try again after it finishes."
                        ),
                    )
    else:
        form = DutyRosterSheetSyncForm(teams_qs=teams_qs)

    ctx = {
        "title": _("Sync duty schedule from Google Sheets"),
        "form": form,
        "report": _public_duty_sync_report(report) if report is not None else None,
        **admin.site.each_context(request),
    }
    return render(request, "admin/analytics/duty_roster_sheet_sync.html", ctx)


class DutyMemberQuickForm(forms.ModelForm):
    """"+ duty member" — a quick reference-directory form right from the
    "Duty roster" page. `team`/`is_active` aren't form fields — the calling
    view sets them (same pattern as `IntakePathQuickForm`)."""

    class Meta:
        model = DutyMember
        fields = ("display_name", "slack_user_id")
        widgets = {
            "display_name": forms.TextInput(
                attrs={"placeholder": gettext_lazy("E.g. Jane Doe")}
            ),
            "slack_user_id": forms.TextInput(attrs={"placeholder": "U0123ABCD"}),
        }


class DutyPageCsvImportForm(forms.Form):
    """The same file input as `DutyRosterImportForm`, without asking for the
    team again — it's already selected on the "Duty roster" page."""

    csv_file = forms.FileField(label=gettext_lazy("CSV file"))
    dry_run = forms.BooleanField(
        required=False,
        initial=True,
        label=gettext_lazy("Validate without saving"),
    )


def _duty_redirect(team_id: int, anchor: str = "") -> HttpResponse:
    url = reverse("admin:duty_page") + f"?team={team_id}"
    if anchor:
        url += f"#{anchor}"
    return redirect(url)


def _duty_report_session_key(team_id: int) -> str:
    return f"duty_sync_report:{team_id}"


def _stash_duty_import_report(request: HttpRequest, team: Team, report: Any) -> None:
    """Bug fix: `duty_page_import_csv_view` is POST-only, but used to render
    the duty page IN PLACE instead of redirecting (breaking Post/Redirect/
    Get) — after the click, the browser stayed on the POST-only URL, and any
    following visit (page refresh, a link from history) sent a GET there →
    405. Stashes the report in the session (a JSON-serializable dict, not a
    dataclass) and always returns a redirect (`_duty_redirect`);
    `duty_page_view` (GET) picks it up once (`session.pop`) — the same trick
    as the messages framework."""
    request.session[_duty_report_session_key(team.id)] = {
        "kind": "import",
        "team_id": team.id,
        "dry_run": report.dry_run,
        "changes": report.changes,
        "created": report.created,
        "updated": report.updated,
        "errors": [{"line": e.line, "message": e.message} for e in report.errors],
    }


def _public_duty_sync_report(report: Any, *, check_only: bool = False) -> dict[str, Any]:
    """Upstream exceptions can contain account addresses, URLs and tokens."""
    status = SyncStatus(
        outcome=report.outcome, check_only=check_only, matched=report.matched, denied=report.denied,
        unchanged=not check_only and not (report.created or report.updated or report.deleted),
    )
    return {
        "matched": report.matched, "check_only": check_only,
        "changes": report.changes, "issues": report.issues,
        "created": report.created, "updated": report.updated, "deleted": report.deleted,
        "members_created": report.members_created, "outcome": report.outcome,
        "label": status.label,
        "errors": [status.label] if report.errors else [],
    }


def _stash_duty_sync_report(request: HttpRequest, team: Team, kind: str, report: Any) -> None:
    """Keep the latest import result separate for each team and source."""
    request.session[_duty_report_session_key(team.id)] = {
        "kind": kind,
        "team_id": team.id,
        **_public_duty_sync_report(report, check_only=request.POST.get("mode") == "check"),
    }


def _duty_role_mismatch(
    team: Team, role_sets: tuple[set[str], set[str]] | None = None,
) -> dict[str, list[str]]:
    """Warn about roles that appear in only one of routing and schedule."""
    roster_roles, zone_roles = role_sets if role_sets is not None else duty_role_sets(team)
    return {
        "roster_only": sorted(roster_roles - zone_roles),
        "zone_only": sorted(zone_roles - roster_roles),
    }


def _duty_page_context(
    request: HttpRequest,
    team: Team | None,
    *,
    import_report: Any | None = None,
    gcal_report: Any | None = None,
    sheet_report: Any | None = None,
) -> dict[str, Any]:
    """Full context for the unified "Duty roster" page for team `team` (or
    `None` — no available teams). Shared by GET (`duty_page_view`) and all
    the POST endpoints below, which re-render the page with the sync/import
    report RIGHT NEXT TO the matrix instead of redirecting to a separate
    page with just numbers."""
    teams_qs = analytics.scoped_teams(request.user)
    access = setup_permissions(request.user)
    ctx: dict[str, Any] = {
        "title": _("Duty schedule"),
        "teams": list(teams_qs),
        "team": team,
        "matrix": None,
        "role_mismatch": None,
        "duty_members": [],
        "calendars": [],
        "add_member_form": DutyMemberQuickForm(),
        "import_form": DutyPageCsvImportForm(),
        "import_report": import_report,
        "gcal_report": gcal_report,
        "sheet_report": sheet_report,
        "gcal_days_ahead": DEFAULT_DAYS_AHEAD,
        "csv_columns": CSV_IMPORT_COLUMNS,
        "sheet_columns": expected_columns("sheet"),
        "can_manage_duty": access["assign"],
        "can_change_member": request.user.has_perm("core.change_dutymember"),
        "can_add_member": request.user.has_perm("core.add_dutymember"),
        "can_clear_duty": request.user.has_perm("core.delete_dutyrosterentry"),
        "can_sync_duty": access["sync"],
        "can_import_duty": request.user.has_perm("core.change_dutyrosterentry"),
        **admin.site.each_context(request),
    }
    if team is not None:
        today = team_today(team)
        ctx["today"] = today
        ctx["duty_timezone"] = team_timezone(team)
        role_sets = duty_role_sets(team)
        ctx["calendar_roles"] = sorted(role_sets[1]) or ["default"]
        roles = sorted(role_sets[0] | role_sets[1])
        ctx["matrix"] = build_month_matrix(team, today, roles=roles)
        ctx["role_mismatch"] = _duty_role_mismatch(team, role_sets)
        ctx["duty_members"] = list(team.duty_members.order_by("display_name"))
        ctx["active_duty_members"] = [member for member in ctx["duty_members"] if member.is_active]
        ctx["calendars"] = list(team.duty_calendars.all())
        ctx["has_active_calendars"] = any(calendar.is_active for calendar in ctx["calendars"])
        ctx["has_daily_calendars"] = any(c.is_active and not c.shared_role for c in ctx["calendars"])
        ctx["has_shared_calendars"] = any(c.is_active and c.shared_role for c in ctx["calendars"])
        sources: list[dict[str, Any]] = []
        for source, name, configured, url_name in (
            ("gcal", _("Google Calendar"), ctx["has_active_calendars"], "admin:duty_page_sync_gcal"),
            ("sheet", _("Google Sheets"), bool(team.duty_sheet_url), "admin:duty_page_sync_sheet"),
        ):
            sources.append({
                "key": source, "name": name, "configured": configured,
                "report": gcal_report if source == "gcal" else sheet_report,
                "status": sync_status(team, source),
                "probe": sync_status(team, source, check_only=True),
                "action_url": reverse(url_name, args=[team.id]),
            })
        ctx["duty_sources"] = sources
        ctx["today_shifts"] = build_today_shifts(
            team, roles=roles, current=CurrentShifts(team, today, calendars=ctx["calendars"]),
            source_statuses={source["key"]: source["status"] for source in sources},
        )
    return ctx


@require_GET
def duty_page_view(request: HttpRequest) -> HttpResponse:
    """Unified "Duty roster" page — same pattern as `intake_tree_view`. One
    available team → auto-selects without a selector (same trick as there:
    with no `?team=` in the GET, falls back to the first available team).

    Bug fix: the sync/import views below used to render this page directly
    from the POST handler — here we pick up their report from the session
    (`session.pop`, once — a second GET no longer sees it) instead of
    receiving it as an argument."""
    teams_qs = analytics.scoped_teams(request.user)
    team = _resolve_team_filter(request, teams_qs) or teams_qs.first()
    report_kwargs: dict[str, Any] = {}
    stashed = (
        request.session.pop(_duty_report_session_key(team.id), None)
        if team is not None
        else None
    )
    if stashed:
        kind = stashed.get("kind")
        if kind == "import":
            report_kwargs["import_report"] = stashed
        elif kind == "gcal":
            report_kwargs["gcal_report"] = stashed
        elif kind == "sheet":
            report_kwargs["sheet_report"] = stashed
    ctx = _duty_page_context(request, team, **report_kwargs)
    return render(request, "admin/analytics/duty_page.html", ctx)


@require_http_methods(["POST"])
@require_model_perm("core.add_dutymember")
def duty_page_add_member_view(request: HttpRequest, team_id: int) -> HttpResponse:
    team = get_object_or_404(analytics.scoped_teams(request.user), id=team_id)
    form = DutyMemberQuickForm(request.POST)
    if not form.is_valid():
        messages.error(
            request,
            _("Could not add the duty officer: %(errors)s")
            % {"errors": _form_errors_text(form)},
        )
        return _duty_redirect(team.id, anchor="members")
    member = form.save(commit=False)
    member.team = team
    member.is_active = True
    try:
        member.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not add the duty officer: %(error)s")
            % {"error": _validation_error_text(exc)},
        )
        return _duty_redirect(team.id, anchor="members")
    member.save()
    messages.success(request, _("Duty officer «%(name)s» added.") % {"name": str(member)})
    return _duty_redirect(team.id, anchor="members")


@require_http_methods(["POST"])
@require_model_perm("core.change_dutymember")
def duty_page_resolve_member_view(request: HttpRequest, team_id: int) -> HttpResponse:
    """«create/match» — fills in the display name for a raw auto-created
    stub (`resolve_member`, `recognized=False`) found by `slack_user_id` —
    the same key the matrix already shows in the warning pill
    (`MatrixCell.uid`)."""
    team = get_object_or_404(analytics.scoped_teams(request.user), id=team_id)
    slack_user_id = (request.POST.get("slack_user_id") or "").strip()
    display_name = (request.POST.get("display_name") or "").strip()
    member = get_object_or_404(DutyMember, team=team, slack_user_id=slack_user_id)
    member.display_name = display_name
    try:
        member.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not save the name: %(error)s") % {"error": _validation_error_text(exc)},
        )
        return _duty_redirect(team.id, anchor="matrix")
    member.save(update_fields=["display_name"])
    messages.success(request, _("Saved."))
    return _duty_redirect(team.id, anchor="matrix")


@require_http_methods(["POST"])
@require_model_perm("core.change_dutymember")
def duty_page_edit_member_view(request: HttpRequest, team_id: int) -> HttpResponse:
    team = get_object_or_404(analytics.scoped_teams(request.user), id=team_id)
    member_id = _int_or_404(request.POST.get("member_id"))
    member = get_object_or_404(DutyMember, team=team, id=member_id)

    update_fields: list[str] = []

    if "display_name" in request.POST:
        display_name = (request.POST.get("display_name") or "").strip()
        if not display_name:
            messages.error(request, _("Name cannot be empty."))
            return _duty_redirect(team.id, anchor="members")
        member.display_name = display_name
        update_fields.append("display_name")

    # Set the desired state explicitly. Submitting the same form twice must be harmless.
    if "set_active" in request.POST:
        member.is_active = request.POST.get("set_active") == "1"
        update_fields.append("is_active")

    if not update_fields:
        return _duty_redirect(team.id, anchor="members")

    try:
        member.full_clean()
    except ValidationError as exc:
        messages.error(
            request,
            _("Could not save the duty officer: %(error)s")
            % {"error": _validation_error_text(exc)},
        )
        return _duty_redirect(team.id, anchor="members")
    member.save(update_fields=update_fields)
    messages.success(request, _("Saved."))
    return _duty_redirect(team.id, anchor="members")


@require_http_methods(["POST"])
@require_model_perm(
    "core.change_dutyrosterentry",
    "core.add_dutyrosterentry",
)
def duty_page_assign_cell_view(
    request: HttpRequest, team_id: int, day: str, role: str
) -> HttpResponse:
    """Clicking a matrix cell → assign/change the duty officer. Always marks
    the entry `source=manual` — even if a sync used to own the cell; the
    next sync run won't touch it anymore (guard in `sheet_sync`/`gcal_sync`
    — `source != its own`)."""
    team = get_object_or_404(analytics.scoped_teams(request.user), id=team_id)
    try:
        on = date.fromisoformat(day)
    except ValueError:
        raise Http404
    anchor = "today-duty" if request.POST.get("from_today") == "1" else "matrix"
    if anchor == "today-duty" and on != team_today(team):
        messages.error(request, _("The date has changed. Check today's schedule and assign the shift again."))
        return _duty_redirect(team.id, anchor=anchor)
    member_id = _int_or_404(request.POST.get("member_id"))
    member = get_object_or_404(DutyMember.objects.filter(team=team, is_active=True), id=member_id)

    entry = DutyRosterEntry.objects.filter(team=team, date=on, role=role).first()
    if entry is None:
        entry = DutyRosterEntry(team=team, date=on, role=role)
    entry.member = member
    entry.source = DutyRosterEntrySource.MANUAL
    try:
        entry.full_clean()
    except ValidationError as exc:
        messages.error(
            request, _("Could not assign: %(error)s") % {"error": _validation_error_text(exc)}
        )
        return _duty_redirect(team.id, anchor=anchor)
    try:
        entry.save()
    except IntegrityError:
        entry = get_object_or_404(DutyRosterEntry, team=team, date=on, role=role)
        entry.member = member
        entry.source = DutyRosterEntrySource.MANUAL
        entry.save(update_fields=["member", "source"])
    return _duty_redirect(team.id, anchor=anchor)


@require_http_methods(["POST"])
@require_model_perm("core.delete_dutyrosterentry")
def duty_page_clear_cell_view(
    request: HttpRequest, team_id: int, day: str, role: str
) -> HttpResponse:
    """«remove duty officer» — deletes the roster entry for (date, role),
    regardless of source (clicking an occupied cell sees and edits whatever
    is actually in the schedule right now, not just manual entries)."""
    team = get_object_or_404(analytics.scoped_teams(request.user), id=team_id)
    try:
        on = date.fromisoformat(day)
    except ValueError:
        raise Http404
    entries = DutyRosterEntry.objects.filter(team=team, date=on, role=role)
    if request.POST.get("from_today") == "1":
        if on == team_today(team):
            entries.filter(source=DutyRosterEntrySource.MANUAL,
                           member_id=_int_or_404(request.POST.get("member_id"))).delete()
        return _duty_redirect(team.id, anchor="today-duty")
    if "member_id" in request.POST:
        entries = entries.filter(member_id=_int_or_404(request.POST["member_id"]), source=request.POST.get("source"))
    entries.delete()
    return _duty_redirect(team.id, anchor="matrix")


@require_http_methods(["POST"])
@require_model_perm("core.delete_dutyrosterentry")
def duty_page_purge_past_view(request: HttpRequest, team_id: int) -> HttpResponse:
    """«remove past shifts» — deletes only dates < today (team's tz), with
    confirmation (a native `required` checkbox, no JS — same pattern as
    `intake_tree_confirm_deactivate_path_view`) and an honest no-op when
    there's nothing in the past to remove."""
    team = get_object_or_404(analytics.scoped_teams(request.user), id=team_id)
    if request.POST.get("confirm") != "on":
        messages.error(request, _("Confirm the checkbox to remove past shifts."))
        return _duty_redirect(team.id, anchor="matrix")
    today = team_today(team)
    deleted, _by_model = DutyRosterEntry.objects.filter(team=team, date__lt=today).delete()
    removed, _interval_counts = DutyCalendarShift.objects.filter(
        calendar__team=team, member__team=team, ends_at__lte=datetime.combine(today, time.min, team_timezone(team)),
    ).delete()
    deleted += removed
    if deleted:
        messages.success(request, _("Removed %(n)s past duty shifts.") % {"n": deleted})
    else:
        messages.info(request, _("Nothing to remove — no past shifts."))
    return _duty_redirect(team.id, anchor="matrix")


@require_http_methods(["POST"])
@require_model_perm("core.change_dutyrosterentry")
def duty_page_import_csv_view(request: HttpRequest, team_id: int) -> HttpResponse:
    """Bug fix: this POST-only view used to render `duty_page.html` IN PLACE
    (breaking Post/Redirect/Get) — after the click, the browser stayed on the
    POST-only URL, and the next visit (F5, a link from history) sent a GET
    here → 405. The report is stashed in the session and we always redirect
    to `duty_page` (see `_stash_duty_import_report`)."""
    team = get_object_or_404(analytics.scoped_teams(request.user), id=team_id)
    form = DutyPageCsvImportForm(request.POST, request.FILES)
    if form.is_valid():
        report = import_roster_csv(
            team, form.cleaned_data["csv_file"], dry_run=form.cleaned_data["dry_run"]
        )
        _stash_duty_import_report(request, team, report)
    else:
        messages.error(
            request, _("Could not import: %(errors)s") % {"errors": _form_errors_text(form)}
        )
    return _duty_redirect(team.id, anchor="sync")


@require_http_methods(["POST"])
@require_model_perm(
    # Same as duty_roster_gcal_sync_view above — this is the duty-page
    # entry point to the same sync_team_roster service.
    "core.change_dutyrosterentry",
    "core.delete_dutyrosterentry",
    "core.add_dutymember",
)
def duty_page_sync_gcal_view(request: HttpRequest, team_id: int) -> HttpResponse:
    """Bug fix — same PRG fix as the CSV import above
    (`duty_page_import_csv_view`): used to render in place → a GET on this
    POST-only URL after the click gave a 405."""
    team = get_object_or_404(analytics.scoped_teams(request.user), id=team_id)
    if request.POST.get("mode", "sync") not in {"check", "sync"}:
        return HttpResponseBadRequest(_("Unknown action."))
    options = {"allow_empty": True} if request.POST.get("allow_empty") == "1" else {}
    try:
        report = (
            sync_team_roster(team, check_only=True, **options)
            if request.POST.get("mode") == "check" else sync_team_roster(team, **options)
        )
    except IntegrityError:
        messages.error(
            request,
            _(
                "Another synchronization is running. Try again after it finishes."
            ),
        )
    else:
        _stash_duty_sync_report(request, team, "gcal", report)
    return _duty_redirect(team.id, anchor="source-gcal")


@require_http_methods(["POST"])
@require_model_perm(
    # Same as duty_roster_sheet_sync_view above — this is the duty-page
    # entry point to the same sync_team_sheet service.
    "core.change_dutyrosterentry",
    "core.delete_dutyrosterentry",
    "core.add_dutymember",
)
def duty_page_sync_sheet_view(request: HttpRequest, team_id: int) -> HttpResponse:
    """Bug fix — same PRG fix as the CSV import/GCal sync above: used to
    render in place → a GET on this POST-only URL after the click gave a
    405."""
    team = get_object_or_404(analytics.scoped_teams(request.user), id=team_id)
    if request.POST.get("mode", "sync") not in {"check", "sync"}:
        return HttpResponseBadRequest(_("Unknown action."))
    if not team.duty_sheet_url:
        messages.error(
            request,
            _(
                "Add a Google Sheets duty schedule link in the team settings first."
            ),
        )
    else:
        options = {"allow_empty": True} if request.POST.get("allow_empty") == "1" else {}
        try:
            report = (
                sync_team_sheet(team, check_only=True, **options)
                if request.POST.get("mode") == "check" else sync_team_sheet(team, **options)
            )
        except IntegrityError:
            messages.error(
                request,
                _(
                    "Another synchronization is running. Try again after it finishes."
                ),
            )
        else:
            _stash_duty_sync_report(request, team, "sheet", report)
    return _duty_redirect(team.id, anchor="source-sheet")


def setup_checklist(user: Any, team_id: Any = None) -> dict[str, Any]:
    """Selected-team setup evidence within the user's existing scope.

    A configured calendar is not proof of a live assignment or connection.
    Historical requests/outcome logs only prove an earlier Slack interaction.
    """

    teams = analytics.scoped_teams(user)
    team: Team | None
    if team_id:
        team = get_object_or_404(teams, pk=positive_id(team_id))
    else:
        team = teams.first()
    access = setup_permissions(user)
    requests_qs = analytics.scoped_request_qs(user).filter(team=team) if team else Request.objects.none()

    has_team = team is not None

    from core.services.team_integrity import active_routing, duty_configuration

    outcomes, incomplete = active_routing(team) if team else ([], [])
    has_schema = bool(outcomes) and not incomplete
    active_ids = {p.pk for p in incomplete} | {
        item.pk if isinstance(item, IntakePath) else item.intake_path_id for item in outcomes
    }
    current = CurrentShifts(team) if team else None
    shifts = build_today_shifts(team, current=current) if team else []
    duty = duty_configuration(team, outcomes, current=current) if team else None
    has_duty = bool(has_schema and duty and not duty["missing_roster"] and not duty["missing_calendar"])
    # Empty schemes can still have a configured manual schedule/calendar.
    if current and not outcomes:
        has_duty = bool(current.get("default").members or (current.default and not current.default.shared_role))
    duty_label = _("Duty filled in")
    if has_schema and duty and not duty["needed"]:
        duty_label = _("Duty not required for this scheme")
    elif duty and duty["calendar_configured"] and not duty["roster_today"]:
        duty_label = _("Duty calendar configured")

    last_request = requests_qs.order_by("-created_at").values_list("created_at", flat=True).first()
    last_reply = (
        IntakeOutcomeLog.objects.filter(team=team).order_by("-created_at")
        .values_list("created_at", flat=True).first() if team else None
    )
    last_activity = max((ts for ts in (last_request, last_reply) if ts), default=None)
    has_bot_tested = last_activity is not None
    queue = None
    if team and access["requests"] and has_bot_tested:
        queue = requests_qs.filter(analytics.OUTCOME_FILTERS["open"]).aggregate(
            open=Count("pk"), deadline=Min("sla_deadline"),
        )

    steps: list[dict[str, Any]] = [
        {
            "number": 1,
            "key": "team",
            "label": _("Team created") if has_team else _("Team"),
            "done": has_team,
            "critical": True,
            "url": reverse("admin:teams"),
            "cta_url": reverse("admin:teams") + "?new=1" if user.is_superuser else None,
            "cta_label": _("Create a team") if user.is_superuser else None,
        },
        {
            "number": 2,
            "key": "schema",
            "label": _("Request routing configured") if has_schema else _("Request routing"),
            "done": has_schema,
            "critical": True,
            "url": reverse("admin:intake_tree"),
            "cta_url": reverse("admin:intake_tree"),
            "cta_label": _("Configure request routing"),
        },
        {
            "number": 3,
            "key": "duty",
            "label": duty_label if has_duty else _("Duty schedule"),
            "done": has_duty,
            "critical": True,
            # Links to the unified "Duty roster" page (`duty_page_view`), not
            # to the bare roster changelist — same logic as the "Schema" step
            # above (link to the lifecycle chapter, not to the model).
            "url": reverse("admin:duty_page"),
            "cta_url": reverse("admin:duty_page"),
            "cta_label": _("Configure duty schedule"),
        },
        {
            "number": 4,
            "key": "bot_tested",
            "label": _("First Slack interaction recorded") if has_bot_tested else _("Activity in Slack"),
            "done": has_bot_tested,
            "critical": True,
            "url": reverse("admin:core_request_changelist"),
            "cta_url": None,
            "cta_label": None,
        },
    ]
    if team is not None:
        for step in steps:
            if step["key"] == "team":
                step["url"] += f"?team={team.pk}"
            if step["key"] != "team":
                for key in ("url", "cta_url"):
                    if step[key]:
                        separator = "?" if "?" not in step[key] else "&"
                        # Request changelists use Django's own FK lookup name.
                        param = "team__id__exact" if step["key"] == "bot_tested" else "team"
                        step[key] += f"{separator}{param}={team.pk}"

    if not access["add_type"]:
        steps[1]["cta_url"] = None
    if not (access["assign"] or access["sync"]):
        steps[2]["cta_url"] = None
    if not access["requests"]:
        steps[3]["url"] = None
    next_item = next((s for s in steps if s["critical"] and not s["done"]), None)
    if team and not team.is_active and next_item and next_item["key"] == "bot_tested":
        next_item = None
    for step in steps:
        if step["done"]:
            step["status"] = "done"
        elif next_item is not None and step["key"] == next_item["key"]:
            step["status"] = "next"
        else:
            step["status"] = "later"

    return {
        "steps": steps,
        "required": [s for s in steps if s["critical"]],
        "optional": [s for s in steps if not s["critical"]],
        "access": access,
        "view_only": not any(allowed for key, allowed in access.items() if key != "requests"),
        "can_enable": bool(team and not team.is_active and has_schema and has_duty and access["settings"]),
        "queue": queue,
        "last_activity": last_activity if access["requests"] else None,
        "today": [shift for shift in shifts if shift["uid"]],
        "unassigned_roles": sorted(duty["unassigned_roles"]) if duty else [],
        "calendar_fallback": duty["calendar_configured"] if duty else False,
        "missing_roster": duty["missing_roster"] if duty else False,
        "path_count": len(active_ids),
        "ready_count": len(active_ids) - len(incomplete),
        "incomplete_paths": incomplete,
        "needs_access": not has_team and not user.is_superuser,
        "all_required_done": bool(team and team.is_active) and all(s["done"] for s in steps if s["critical"]),
        "next_item": next_item,
        "first_team": team,
        "team": team,
        "teams": teams,
        "trigger_prefix": get_trigger_prefix(team),
        "test_command": f"{get_trigger_prefix(team)}{team.trigger}" if team and team.is_active else "",
        "connection_status": "unknown",
    }
