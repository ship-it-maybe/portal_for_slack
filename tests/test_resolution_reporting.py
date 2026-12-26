"""Resolution reporting keeps first replies, explicit solutions and cancellations distinct."""

import csv
import io
from datetime import timedelta

import pytest
from django.contrib import admin
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import RequestFactory
from django.utils import timezone

from core.admin import export_requests_csv
from core.models import Request, RequestEpisode, Team
from core.services import analytics

pytestmark = pytest.mark.django_db


@pytest.fixture
def sample():
    now = timezone.now()
    team = Team.objects.create(trigger="resolution", internal_channel_id="CP", created_by="test")

    def make(n, **kwargs):
        req = Request.objects.create(team=team, source_channel_id="CS", source_root_ts=str(n),
            source_invocation_ts=str(n), author_user_id="UA",
            resolution_workflow=kwargs.pop("resolution_workflow", True),
            **kwargs)
        Request.objects.filter(pk=req.pk).update(created_at=now-timedelta(hours=4))
        req.refresh_from_db()
        return req

    return now, team, make


def test_reply_is_not_resolution_and_cancellation_is_not_sla_success(sample):
    """A progress reply used to look successful although the resolution deadline expired."""
    now, _, make = sample
    make(1, answered_at=now-timedelta(hours=2), first_response_seconds=60,
         sla_deadline=now-timedelta(hours=1))
    make(2, status="closed", cancellation_reason="duplicate", sla_deadline=now-timedelta(hours=1))
    make(3, resolution_workflow=False, status="answered", answered_at=now,
         sla_deadline=now+timedelta(hours=1))
    result = analytics.summary(Request.objects.all(), now=now)
    assert result["resolved"] == 0
    assert result["first_replied"] == 2
    assert result["cancelled"] == 1
    assert result["sla_total"] == 2
    assert result["breached"] == 1
    assert result["sla_compliance_pct"] == 50.0


def test_reopened_request_preserves_historical_breach_and_resolution_duration(sample):
    """A fresh deadline cannot erase a late completed period or confuse reply and solution time."""
    now, _, make = sample
    req = make(1, sla_deadline=now+timedelta(hours=2), work_period=2,
               answered_at=now, first_response_seconds=30)
    RequestEpisode.objects.create(request=req, seq=1, kind="initial",
        started_at=now-timedelta(hours=4), sla_deadline=now-timedelta(hours=3),
        ended_at=now-timedelta(hours=2), end_reason="resolved", ended_by_user_id="UR")
    RequestEpisode.objects.create(request=req, seq=2, kind="reopen", started_at=now,
        sla_deadline=req.sla_deadline)
    for result in (analytics.summary(Request.objects.all(), now=now),
                   analytics.team_load(Request.objects.all(), now=now)[0]):
        assert result["total"] == 1
        assert result["breached"] == 1
        assert result["resolution_count"] == 1
        assert result["avg_resolution_seconds"] == 7200
        assert result["avg_frs"] == 30
    members = {r["user_id"]: r for r in analytics.member_load(Request.objects.all(), now=now)}
    assert members["UR"]["resolved_count"] == 1


def test_exports_distinguish_solution_cancellation_and_current_owner(sample, tmp_path):
    now, _, make = sample
    req = make(1, status="resolved", resolved_at=now, resolved_by_user_id="UR",
               answered_at=now-timedelta(hours=1), assignee_user_id="UOWNER")
    path = tmp_path / "report.csv"
    call_command("export_analytics", out=str(path), stdout=io.StringIO())
    response = export_requests_csv(admin.site._registry[Request], RequestFactory().get("/"),
                                   Request.objects.filter(pk=req.pk))
    for raw in (path.read_text(encoding="utf-8-sig"), response.content.decode("utf-8-sig")):
        row = next(csv.DictReader(io.StringIO(raw), delimiter=";"))
        assert row["resolved_at"] == now.isoformat()
        assert row["resolved_by_user_id"] == "UR"
        assert row["assignee_user_id"] == "UOWNER"
        assert row["cancellation_reason"] == ""
        assert row["resolution_workflow"] == "True"


def test_resolution_admin_cannot_bypass_lifecycle_transitions(sample):
    _, _, make = sample
    req = make(1)
    readonly = admin.site._registry[Request].get_readonly_fields(RequestFactory().get("/"), req)
    assert {"status", "sla_deadline", "assignee_user_id", "resolved_at", "cancellation_reason"} <= set(readonly)


def test_legacy_admin_cannot_reclassify_history_as_resolution_solution(sample):
    _, _, make = sample
    req = make(1, resolution_workflow=False, status="answered")
    readonly = admin.site._registry[Request].get_readonly_fields(RequestFactory().get("/"), req)
    assert {"resolution_workflow", "resolved_at", "resolved_by_user_id", "cancellation_reason"} <= set(readonly)


def test_legacy_form_excludes_resolution_fields_and_status(sample, admin_client):
    _, _, make = sample
    req = make(1, resolution_workflow=False)
    response = admin_client.get(f"/admin/core/request/{req.pk}/change/")
    assert response.status_code == 200
    assert b'field-resolution_workflow' not in response.content
    assert b'field-work_period' not in response.content
    assert b'value="resolved"' not in response.content


def test_resolution_admin_only_displays_lifecycle_and_link_to_actual_solution(sample, admin_client):
    now, _, make = sample
    req = make(1, status="resolved", resolved_at=now, resolution_ts="15.000100", resolved_by_user_id="USOLVER")
    url = f"/admin/core/request/{req.pk}/change/"
    response = admin_client.get(url, HTTP_ACCEPT_LANGUAGE="ru")
    assert response.status_code == 200
    assert b'archives/CS/p15000100?thread_ts=1' in response.content
    assert b'name="_save"' not in response.content
    assert b'deletelink' not in response.content
    assert admin_client.post(url, {"status": "open"}).status_code == 403
    assert admin_client.post("/admin/core/request/", {
        "action": "delete_selected", "_selected_action": [req.pk], "post": "yes",
    }).status_code == 403
    req.refresh_from_db()
    assert req.status == "resolved"


def test_team_report_uses_real_command_and_separates_unrouted_requests(sample, admin_client):
    _, team, make = sample
    team.trigger_prefix = "~"
    team.save()
    make(1)
    other = Team.objects.create(trigger="second", internal_channel_id="CO", created_by="test")
    Request.objects.create(team=other, source_channel_id="CO", source_root_ts="2", author_user_id="UA")
    response = admin_client.get("/admin/analytics/team-load/")
    assert b"~resolution" in response.content
    assert b"!resolution" not in response.content
    assert len(response.context["zone_rows"]) == 2


def test_dashboard_shows_resolution_metrics_and_filters_historical_resolver(sample, client):
    now, _, make = sample
    req = make(1, work_period=2, sla_deadline=now+timedelta(hours=1), assignee_user_id="UOWNER")
    RequestEpisode.objects.create(request=req, seq=1, kind="initial",
        started_at=now-timedelta(hours=2), ended_at=now-timedelta(hours=1),
        end_reason="resolved", ended_by_user_id="UHISTORY")
    user = User.objects.create_superuser("reporter", "reporter@example.test", "test")
    client.force_login(user)
    response = client.get("/admin/analytics/team-load/", HTTP_ACCEPT_LANGUAGE="en")
    assert response.status_code == 200
    assert b"Average resolution time" in response.content
    assert b"Cancelled" in response.content
    response = client.get("/admin/analytics/member-load/?member=UHISTORY", HTTP_ACCEPT_LANGUAGE="en")
    assert response.status_code == 200
    assert b"UHISTORY" in response.content
    assert b"Resolutions (all work periods)" in response.content


def test_resolution_aggregates_keep_single_query_and_scoped_totals(sample, django_assert_num_queries):
    now, team, make = sample
    make(1, status="resolved", resolved_at=now, resolved_by_user_id="UR")
    other = Team.objects.create(trigger="other", internal_channel_id="CO", created_by="test")
    Request.objects.create(team=other, source_channel_id="CO", source_root_ts="other",
        source_invocation_ts="other", author_user_id="UA", resolution_workflow=True,
        status="resolved", resolved_at=now)
    qs = Request.objects.filter(team=team)
    with django_assert_num_queries(1):
        result = analytics.summary(qs, now=now)
    assert result["resolved"] == 1
    with django_assert_num_queries(1):
        rows = analytics.team_load(qs, now=now)
    assert len(rows) == 1
    assert rows[0]["resolved"] == 1


def test_resolution_breach_is_visible_for_current_assignee_without_first_reply(sample):
    now, _, make = sample
    make(1, assignee_user_id="UOWNER", sla_deadline=now-timedelta(hours=1))
    row = next(r for r in analytics.member_load(Request.objects.all(), now=now) if r["user_id"] == "UOWNER")
    assert row["breached"] == 1


def test_cancellation_of_new_period_keeps_earlier_resolution_and_breach(sample):
    now, _, make = sample
    req = make(1, status="closed", cancellation_reason="withdrawn", work_period=2)
    RequestEpisode.objects.create(
        request=req, seq=1, kind="initial", started_at=now-timedelta(hours=4),
        sla_deadline=now-timedelta(hours=3), ended_at=now-timedelta(hours=2),
        end_reason="resolved", ended_by_user_id="USOLVER",
    )
    RequestEpisode.objects.create(
        request=req, seq=2, kind="reopen", started_at=now-timedelta(hours=1),
        sla_deadline=now+timedelta(hours=1), ended_at=now, end_reason="withdrawn",
    )
    summary = analytics.summary(Request.objects.all(), now=now)
    assert summary["cancelled"] == 1 and summary["resolved"] == 0
    assert summary["resolution_count"] == summary["breached"] == summary["sla_total"] == 1
    assert summary["avg_resolution_seconds"] == 7200
    rows = analytics.member_load(Request.objects.all(), now=now)
    assert [(r["user_id"], r["resolved_count"]) for r in rows] == [("USOLVER", 1)]


def test_current_and_initial_assignee_count_only_one_involvement_per_request(sample):
    now, _, make = sample
    make(1, duty_user_id="UA", assignee_user_id="UA", answered_by_user_id="UA", answered_at=now,
         status="resolved", resolved_at=now, resolved_by_user_id="UA")
    members = analytics.member_load(Request.objects.all(), now=now)
    assert members[0]["teams"] == {"resolution": 1}


def test_counts_and_filters_use_one_outcome_per_request_including_archived(sample, admin_client):
    now, _, make = sample
    old = make(1, resolution_workflow=False, status="closed")
    solved = make(2, status="closed", resolved_at=now, closed_at=now)
    cancelled = make(3, status="closed", cancellation_reason="withdrawn", closed_at=now)
    for row in (analytics.summary(Request.objects.all()), analytics.team_load(Request.objects.all())[0]):
        assert row["resolved"] == row["cancelled"] == row["closed"] == 1
        assert row["total"] == row["closed"] + row["resolved"] + row["cancelled"]
    for status, req in (("closed", old), ("resolved", solved), ("cancelled", cancelled)):
        report = admin_client.get(f"/admin/analytics/team-load/?status={status}")
        assert report.context["summary"]["total"] == report.context["summary"][status] == 1
        records = admin_client.get(f"/admin/core/request/?status__exact={status}")
        assert list(records.context["cl"].result_list) == [req]


def test_same_domain_is_not_counted_twice_when_path_was_added_later(sample):
    from core.models import IntakePath, Zone

    _, team, make = sample
    path = IntakePath.objects.create(team=team, name="Question")
    zone = Zone.objects.create(team=team, name="Support", intake_path=path)
    make(1, zone=zone)
    make(2, zone=zone, intake_path=path)
    assert [row["total"] for row in analytics.zone_breakdown(Request.objects.all())] == [2]


def test_russian_record_and_list_show_solution_context(sample, admin_client):
    now, _, make = sample
    req = make(1, status="open", sla_deadline=now, assignee_user_id="UOWNER",
               question_addition="Только дополнение", waiting_for="partner")
    RequestEpisode.objects.create(request=req, seq=1, kind="initial", started_at=now)
    detail = admin_client.get(f"/admin/core/request/{req.pk}/change/", HTTP_ACCEPT_LANGUAGE="ru")
    assert b"initial<" not in detail.content
    assert now.isoformat(sep=" ").encode() not in detail.content
    page = admin_client.get("/admin/core/request/", HTTP_ACCEPT_LANGUAGE="ru")
    body = page.content.decode()
    assert all(text in body for text in ("Только дополнение", "UOWNER", "Ждём партнёра"))
