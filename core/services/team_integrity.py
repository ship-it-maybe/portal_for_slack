"""Check team settings for incomplete routes and other setup problems."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict

from django.utils.translation import gettext as _

from core.models import DutyCalendar, IntakePath, Team, Zone, ZoneOutcomeType
from core.services.duty.roster import get_roster_duty
from core.services.intake import MAX_STATIC_SELECT_OPTIONS, has_direct_outcome, outcome_problems, resolve_outcome


@dataclass(frozen=True)
class IntegrityIssue:
    level: str  # "warning" | "error"
    message: str


def active_routing(team: Team) -> tuple[list[IntakePath | Zone], list[IntakePath]]:
    """Return the enabled routes reachable in Slack and the request types needing repair."""
    paths = list(IntakePath.objects.filter(team=team, is_active=True).select_related("template", "duty_calendar"))
    # The limit applies separately to each Slack menu. Never require a duty shift for an
    # unreachable choice, but do flag its request type so an owner can repair the scheme.
    limit = MAX_STATIC_SELECT_OPTIONS
    branches: dict[int, list[Zone]] = {}
    departments: dict[int, list[Zone]] = {}
    zones = Zone.objects.filter(team=team, intake_path_id__in=[p.pk for p in paths[:limit]], is_active=True)
    for zone in zones.select_related(
        "template", "duty_calendar", "intake_path__duty_calendar",
        "parent__template", "parent__duty_calendar", "parent__intake_path__duty_calendar",
    ):
        if zone.parent_id is not None:
            if zone.parent and zone.parent.intake_path_id == zone.intake_path_id:
                departments.setdefault(zone.parent_id, []).append(zone)
        elif zone.intake_path_id is not None:
            branches.setdefault(zone.intake_path_id, []).append(zone)

    routes: list[IntakePath | Zone] = []
    incomplete = []
    for path in paths[:limit]:
        topics = branches.get(path.pk, [])
        if has_direct_outcome(path):
            if not topics:
                routes.append(path)
            if topics or outcome_problems(path):
                incomplete.append(path)
            continue
        invalid = not topics or len(topics) > limit
        for topic in topics[:limit]:
            children = departments.get(topic.pk, [])
            branch = [topic, *children[:limit]]
            routes.extend(branch)
            if len(children) > limit or any(outcome_problems(zone) for zone in branch):
                invalid = True
        if invalid:
            incomplete.append(path)
    incomplete.extend(paths[limit:])
    return routes, incomplete


def check_team(team: Team) -> list[IntegrityIssue]:
    issues: list[IntegrityIssue] = []
    if not team.is_active:
        return issues
    routes, incomplete = active_routing(team)
    invalid = bool(incomplete)
    if not routes:
        issues.append(IntegrityIssue("warning", _("No active request route. Add a request type and a bot action.")))
        # Legacy ungrouped topics still need accurate duty warnings on their form.
        routes.extend(Zone.objects.filter(team=team, intake_path__isnull=True, is_active=True))
        invalid = invalid or any(outcome_problems(route) for route in routes)
    if invalid:
        issues.append(IntegrityIssue("warning", _(
            "Some bot actions need attention. Check the request routing scheme.")))
    duty = duty_configuration(team, routes)
    if duty["missing_roster"]:
        issues.append(IntegrityIssue("warning", _(
            "No one is assigned today for a duty action. Fill the matching role on the Duty page.")))
    if duty["missing_calendar"]:
        issues.append(IntegrityIssue("warning", _(
            "Some request routes have no duty assignment today or active calendar fallback. Assign a person or "
            "set a default calendar.")))
    return issues


class DutyConfiguration(TypedDict):
    needed: bool
    roster_today: bool
    calendar_configured: bool
    missing_roster: bool
    missing_calendar: bool
    unassigned_roles: set[str]


def duty_configuration(
    team: Team, routes: list[Zone | IntakePath], *, today: dict[str, str | None] | None = None,
) -> DutyConfiguration:
    """Check supported assignment sources without claiming a live calendar lookup."""
    state: DutyConfiguration = {
        "needed": False, "roster_today": True, "calendar_configured": False,
        "missing_roster": False, "missing_calendar": False, "unassigned_roles": set(),
    }
    has_default = DutyCalendar.objects.filter(team=team, is_active=True, is_default=True).exists()
    parent_ids = {r.parent_id for r in routes if isinstance(r, Zone) and r.parent_id}
    roster: dict[str, str | None] = {} if today is None else dict(today)
    for route in routes:
        if isinstance(route, Zone) and route.pk in parent_ids:
            # Active departments supply the role; the parent isn't a separate selection.
            continue
        outcome = resolve_outcome(route)
        if outcome.outcome_type not in (ZoneOutcomeType.MIRROR, ZoneOutcomeType.DUTY_PING):
            continue
        state["needed"] = True
        role = outcome.duty_role or "default"
        if today is None and role not in roster:
            roster[role] = get_roster_duty(team, role)
        if roster.get(role):
            continue
        state["roster_today"] = False
        state["unassigned_roles"].add(role)
        if outcome.outcome_type == ZoneOutcomeType.DUTY_PING:
            state["missing_roster"] = True
            continue
        calendar_owner = route.parent if isinstance(route, Zone) and route.parent is not None else route
        own_calendar = calendar_owner.duty_calendar
        path = calendar_owner.intake_path if isinstance(calendar_owner, Zone) else None
        parent_calendar = path.duty_calendar if path else None
        has_own = any(cal and cal.is_active and cal.team_id == team.pk for cal in (own_calendar, parent_calendar))
        if not has_own and not has_default:
            state["missing_calendar"] = True
        else:
            state["calendar_configured"] = True
    return state
