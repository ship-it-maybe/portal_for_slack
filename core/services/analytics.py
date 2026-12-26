"""Compute request and workload metrics from permission-scoped queries."""

from __future__ import annotations

from collections import OrderedDict
from datetime import date, datetime, time, timedelta
from typing import Any, TypedDict, cast

from django.db.models import (
    Aggregate,
    Avg,
    CharField,
    Count,
    Case,
    Exists,
    F,
    FloatField,
    Q,
    OuterRef,
    QuerySet,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Extract, TruncDate
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_stubs_ext import WithAnnotations

from core.models import Request, RequestEpisode, RequestStatus, Team, Zone

# Archiving a resolution must not change its outcome or count the same request twice.
OUTCOME_CHOICES = [*RequestStatus.choices, ("cancelled", _("Cancelled"))]
OUTCOME_FILTERS = {
    "open": Q(status="open"),
    "answered": Q(status="answered"),
    "closed": Q(status="closed", resolved_at__isnull=True, cancellation_reason=""),
    "resolved": Q(resolution_workflow=True, cancellation_reason="", resolved_at__isnull=False),
    "cancelled": Q(resolution_workflow=True) & ~Q(cancellation_reason=""),
}

DEFAULT_PERIOD_DAYS = 30

MAX_PERIOD_DAYS = 366


class Median(Aggregate):

    function = "PERCENTILE_CONT"
    name = "Median"
    output_field = FloatField()
    template = "%(function)s(0.5) WITHIN GROUP (ORDER BY %(expressions)s)"
    allow_distinct = False


def user_team_ids(user: Any) -> list[int]:
    """Current direct and group team grants, independent of model permissions."""
    if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return []
    return list(Team.objects.filter(
        Q(memberships__user=user) | Q(group_memberships__group__user=user)
    ).order_by("pk").values_list("pk", flat=True).distinct())


def scoped_teams(user: Any) -> QuerySet[Team]:
    """Teams visible to this viewer."""
    qs = Team.objects.all().order_by("trigger")
    if getattr(user, "is_superuser", False):
        return qs
    return qs.filter(id__in=user_team_ids(user))


def scoped_request_qs(user: Any) -> QuerySet[Request]:
    """Apply team access before computing totals."""
    qs = Request.objects.all()
    if getattr(user, "is_superuser", False):
        return qs
    return qs.filter(team_id__in=user_team_ids(user))


def scoped_zones(user: Any, team: Team | None = None) -> QuerySet[Zone]:
    qs = Zone.objects.filter(is_active=True).select_related("team")
    if not getattr(user, "is_superuser", False):
        qs = qs.filter(team_id__in=user_team_ids(user))
    if team is not None:
        qs = qs.filter(team=team)
    return qs.order_by("team__trigger", "sort_order", "name")


def parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return datetime.strptime(raw.strip(), "%Y-%m-%d").date()
    except (ValueError, AttributeError):
        return None


def resolve_period(
    date_from: str | None,
    date_to: str | None,
    *,
    now: datetime | None = None,
) -> tuple[date, date]:
    now = now or timezone.now()
    today = timezone.localdate(now)
    d_to = parse_date(date_to) or today
    d_from = parse_date(date_from) or (d_to - timedelta(days=DEFAULT_PERIOD_DAYS))
    if d_from > d_to:
        d_from, d_to = d_to, d_from
    min_d_from = d_to - timedelta(days=MAX_PERIOD_DAYS)
    if d_from < min_d_from:
        d_from = min_d_from
    return d_from, d_to


def filter_period(qs: QuerySet[Request], d_from: date, d_to: date) -> QuerySet[Request]:
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(d_from, time.min), tz)
    end = timezone.make_aware(datetime.combine(d_to + timedelta(days=1), time.min), tz)
    return qs.filter(created_at__gte=start, created_at__lt=end)


def _breach_q(now: datetime | None = None) -> Q:
    """Legacy reply SLA, or resolution SLA including previous work periods."""
    now = now or timezone.now()
    legacy = Q(resolution_workflow=False, sla_deadline__isnull=False) & (
        Q(answered_at__isnull=False, answered_at__gt=F("sla_deadline"))
        | Q(answered_at__isnull=True, sla_deadline__lt=now)
    )
    resolution = Q(resolution_workflow=True) & (
        Q(_historical_breach=True)
        | Q(cancellation_reason="", sla_deadline__isnull=False) & (
            Q(resolved_at__gt=F("sla_deadline"))
            | Q(resolved_at__isnull=True, sla_deadline__lt=now)
        )
    )
    return legacy | resolution


class _PeriodMetrics(TypedDict):
    _historical_breach: bool
    _historical_sla: bool
    _resolution_count: int
    _resolution_seconds: float | None


def reporting_queryset(
    qs: QuerySet[Request], now: datetime | None = None,
) -> QuerySet[WithAnnotations[Request, _PeriodMetrics]]:
    """Correlated period aggregates preserve one row per scoped request."""
    now = now or timezone.now()
    periods = RequestEpisode.objects.filter(request_id=OuterRef("pk"))
    eligible = periods.exclude(end_reason__in=["duplicate", "withdrawn"])
    late = eligible.filter(sla_deadline__isnull=False).filter(
        Q(ended_at__gt=F("sla_deadline"))
        | Q(ended_at__isnull=True, sla_deadline__lt=now)
        | Q(breach_notified_at__isnull=False)
    )
    solved = periods.filter(end_reason="resolved", ended_at__isnull=False).order_by().values("request_id").annotate(
        count=Count("pk"), seconds=Sum(Extract(F("ended_at") - F("started_at"), "epoch")),
    )
    active_solution = Q(resolution_workflow=True, cancellation_reason="", resolved_at__isnull=False)
    annotated = qs.annotate(
        _historical_breach=Exists(late),
        _historical_sla=Exists(eligible.filter(sla_deadline__isnull=False)),
        _resolution_count=Case(
            When(resolution_workflow=True, then=Coalesce(
                Subquery(solved.values("count")[:1]),
                Case(When(active_solution, then=Value(1)), default=Value(0)),
            )),
            default=Value(0),
        ),
        _resolution_seconds=Case(
            When(resolution_workflow=True, then=Coalesce(
                Subquery(solved.values("seconds")[:1]),
                Case(When(active_solution, then=Extract(F("resolved_at") - F("created_at"), "epoch")),
                     output_field=FloatField()),
            )),
            output_field=FloatField(),
        ),
    )
    return cast("QuerySet[WithAnnotations[Request, _PeriodMetrics]]", annotated)


def _sla_q() -> Q:
    return (Q(resolution_workflow=False, sla_deadline__isnull=False)
            | Q(resolution_workflow=True)
            & (Q(cancellation_reason="", sla_deadline__isnull=False) | Q(_historical_sla=True)))


def _finish_resolution_metrics(row: dict[str, Any]) -> None:
    count = row["resolution_count"] or 0
    row["resolution_count"] = count
    row["avg_resolution_seconds"] = row.pop("resolution_seconds") / count if count else None


def summary(qs: QuerySet[Request], *, now: datetime | None = None) -> dict[str, Any]:
    breach = _breach_q(now)
    agg = reporting_queryset(qs, now).aggregate(
        total=Count("id"),
        open=Count("id", filter=Q(status="open")),
        answered=Count("id", filter=Q(status="answered")),
        first_replied=Count("id", filter=Q(answered_at__isnull=False)),
        closed=Count("id", filter=OUTCOME_FILTERS["closed"]),
        resolved=Count("id", filter=OUTCOME_FILTERS["resolved"]),
        cancelled=Count("id", filter=OUTCOME_FILTERS["cancelled"]),
        resolution_count=Sum("_resolution_count"),
        resolution_seconds=Sum("_resolution_seconds"),
        urgent=Count("id", filter=Q(urgency="urgent")),
        normal=Count("id", filter=Q(urgency="normal")),
        avg_frs=Avg("first_response_seconds"),
        median_frs=Median("first_response_seconds"),
        sla_total=Count("id", filter=_sla_q()),
        breached=Count("id", filter=breach),
    )
    agg["sla_compliance_pct"] = _compliance_pct(agg["sla_total"], agg["breached"])
    _finish_resolution_metrics(agg)
    return agg


def team_load(qs: QuerySet[Request], *, now: datetime | None = None) -> list[dict[str, Any]]:
    breach = _breach_q(now)
    rows = list(
        reporting_queryset(qs, now).values("team", "team__trigger")
        .annotate(
            total=Count("id"),
            open=Count("id", filter=Q(status="open")),
            answered=Count("id", filter=Q(status="answered")),
            first_replied=Count("id", filter=Q(answered_at__isnull=False)),
            closed=Count("id", filter=OUTCOME_FILTERS["closed"]),
            resolved=Count("id", filter=OUTCOME_FILTERS["resolved"]),
            cancelled=Count("id", filter=OUTCOME_FILTERS["cancelled"]),
            resolution_count=Sum("_resolution_count"),
            resolution_seconds=Sum("_resolution_seconds"),
            urgent=Count("id", filter=Q(urgency="urgent")),
            normal=Count("id", filter=Q(urgency="normal")),
            avg_frs=Avg("first_response_seconds"),
            median_frs=Median("first_response_seconds"),
            sla_total=Count("id", filter=_sla_q()),
            breached=Count("id", filter=breach),
        )
        .order_by("team__trigger")
    )
    for r in rows:
        r["sla_compliance_pct"] = _compliance_pct(r["sla_total"], r["breached"])
        _finish_resolution_metrics(r)
    return rows


def zone_breakdown(qs: QuerySet[Request]) -> list[dict[str, Any]]:
    rows = list(
        qs.annotate(
            route_name=Coalesce(
                "zone__name",
                "intake_path__name",
                Value("", output_field=CharField()),
            )
        )
        .values("team", "zone", "route_name")
        .annotate(total=Count("id"))
        .order_by("-total")
    )
    for row in rows:
        row["zone__name"] = row.pop("route_name")
    return rows


def daily_activity(
    qs: QuerySet[Request], d_from: date, d_to: date
) -> list[dict[str, Any]]:
    created = {
        row["day"]: row["c"]
        for row in qs.annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(c=Count("id"))
    }
    answered = {
        row["day"]: row["c"]
        for row in qs.filter(answered_at__isnull=False)
        .annotate(day=TruncDate("answered_at"))
        .values("day")
        .annotate(c=Count("id"))
    }
    out: list[dict[str, Any]] = []
    cur = d_from
    while cur <= d_to:
        out.append(
            {"day": cur, "created": created.get(cur, 0), "answered": answered.get(cur, 0)}
        )
        cur += timedelta(days=1)
    return out


def member_load(
    qs: QuerySet[Request], *, now: datetime | None = None
) -> list[dict[str, Any]]:
    qs = reporting_queryset(qs, now)
    breach = _breach_q(now)
    members: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def _entry(uid: str) -> dict[str, Any]:
        if uid not in members:
            members[uid] = {
                "user_id": uid,
                "duty_count": 0,
                "answered_count": 0,
                "resolved_count": 0,
                "assigned_count": 0,
                "avg_frs": None,
                "median_frs": None,
                "breached": 0,
                "teams": {},
            }
        return members[uid]

    for row in (
        qs.exclude(duty_user_id="")
        .values("duty_user_id")
        .annotate(c=Count("id"))
    ):
        _entry(row["duty_user_id"])["duty_count"] = row["c"]

    for row in qs.filter(resolution_workflow=True).annotate(
        owner=Case(When(assignee_user_id="", then=F("duty_user_id")), default=F("assignee_user_id")),
    ).exclude(owner="").values("owner").annotate(c=Count("id"), breached=Count("id", filter=breach)):
        entry = _entry(row["owner"])
        entry["assigned_count"] = row["c"]
        entry["breached"] = row["breached"]
    resolutions = RequestEpisode.objects.filter(
        request_id__in=qs.filter(resolution_workflow=True).values("pk"),
        end_reason="resolved", ended_at__isnull=False,
    ).exclude(ended_by_user_id="")
    for row in resolutions.values("ended_by_user_id").annotate(c=Count("id")):
        _entry(row["ended_by_user_id"])["resolved_count"] = row["c"]
    for row in qs.filter(resolution_workflow=True, cancellation_reason="", resolved_at__isnull=False).exclude(
        resolved_by_user_id="",
    ).exclude(episodes__end_reason="resolved").values("resolved_by_user_id").annotate(c=Count("id")):
        _entry(row["resolved_by_user_id"])["resolved_count"] += row["c"]

    for row in (
        qs.exclude(answered_by_user_id="")
        .values("answered_by_user_id")
        .annotate(
            c=Count("id"),
            avg_frs=Avg("first_response_seconds"),
            median_frs=Median("first_response_seconds"),
            breached=Count("id", filter=breach & Q(resolution_workflow=False)),
        )
    ):
        e = _entry(row["answered_by_user_id"])
        e["answered_count"] = row["c"]
        e["avg_frs"] = row["avg_frs"]
        e["median_frs"] = row["median_frs"]
        e["breached"] += row["breached"]

    # Count a request only once for a person who held several roles on it.
    roles = ("duty_user_id", "answered_by_user_id", "assignee_user_id", "resolved_by_user_id")
    for index, field in enumerate(roles):
        unique = qs.exclude(**{field: ""})
        for other in roles[:index]:
            unique = unique.exclude(**{field: F(other)})
        for row in unique.values(field, "team__trigger").annotate(c=Count("id")):
            member = members.get(row[field])
            if member is None:
                continue
            trigger = row["team__trigger"]
            member["teams"][trigger] = member["teams"].get(trigger, 0) + row["c"]
    historical = resolutions
    for role in roles:
        historical = historical.exclude(ended_by_user_id=F(f"request__{role}"))
    for row in historical.values("ended_by_user_id", "request__team__trigger").annotate(
        c=Count("request_id", distinct=True),
    ):
        teams = _entry(row["ended_by_user_id"])["teams"]
        trigger = row["request__team__trigger"]
        teams[trigger] = teams.get(trigger, 0) + row["c"]

    names = dict(
        qs.exclude(author_name="").values_list("author_user_id", "author_name")
    )
    for uid, e in members.items():
        e["display_name"] = names.get(uid, "")
        e["teams_label"] = ", ".join(
            f"{t}×{c}" for t, c in sorted(e["teams"].items())
        )

    return sorted(
        members.values(),
        key=lambda m: (m["answered_count"], m["duty_count"]),
        reverse=True,
    )


def _compliance_pct(sla_total: int | None, breached: int | None) -> float | None:
    if not sla_total:
        return None
    return round((sla_total - (breached or 0)) * 100.0 / sla_total, 1)
