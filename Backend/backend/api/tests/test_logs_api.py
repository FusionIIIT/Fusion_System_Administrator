"""The Logs page's API: staff only, filtered by time and app, never a 500 on odd input."""
import csv
import datetime
import io

from django.contrib.auth.models import User
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from iam.models import LoginAttempt

from ..models import (ArchiveLog, BackupRecord, CollectorState, FacultyStatusChange, HealthSnapshot,
                      LogEvent, LogIssue, RequestLog)
from ..models.erp import RoleHistory

DB = "system_db"


def iso(dt):
    return dt.isoformat()


class LogsApiBase(APITestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        self.staff = User.objects.db_manager(DB).create_user("op1", password="x", is_staff=True)
        self.client.force_authenticate(self.staff)
        self.now = timezone.now().replace(microsecond=0)
        # Ends a little after "now", so rows stamped automatically during the test fall inside.
        end = self.now + datetime.timedelta(minutes=5)
        self.window = {"from": iso(end - datetime.timedelta(hours=24)), "to": iso(end)}

    def get(self, name, args=None, **params):
        query = dict(self.window)
        query.update(params)
        return self.client.get(reverse(name, args=args), query)

    def event(self, minutes_ago, **fields):
        values = dict(ts=self.now - datetime.timedelta(minutes=minutes_ago), app="fusion", level="error",
                      kind="log", logger="django.request", message="Internal Server Error: /api/x/",
                      source_cursor=f"c{LogEvent.objects.count()}-{minutes_ago}-{fields.get('message', '')}")
        values.update(fields)
        return LogEvent.objects.create(**values)

    def request_row(self, minutes_ago, **fields):
        values = dict(ts=self.now - datetime.timedelta(minutes=minutes_ago), app="fusion", method="GET",
                      path="/api/x/1/", path_pattern="/api/x/:id/", status=200, request_time_ms=50,
                      ip="10.0.0.5", line_key=f"k{RequestLog.objects.count()}")
        values.update(fields)
        return RequestLog.objects.create(**values)

    def issue(self, **fields):
        values = dict(fingerprint=f"fp{LogIssue.objects.count()}", app="fusion", exc_type="KeyError",
                      title="KeyError: 'NS1001'", culprit="applications/examination/api/views.py:submit",
                      first_seen=self.now - datetime.timedelta(hours=2), last_seen=self.now, count=0)
        values.update(fields)
        return LogIssue.objects.create(**values)


class AccessTests(LogsApiBase):
    def test_non_staff_gets_403_everywhere(self):
        plain = User.objects.db_manager(DB).create_user("viewer", password="x")
        self.client.force_authenticate(plain)
        issue = self.issue()
        for name, args in (("logs-overview", None), ("logs-issues", None), ("logs-issue", [issue.pk]),
                           ("logs-events", None), ("logs-requests", None), ("logs-security", None),
                           ("logs-activity", None), ("logs-tail", None), ("logs-health", None)):
            with self.subTest(name=name):
                self.assertEqual(self.get(name, args).status_code, 403)
        response = self.client.post(reverse("logs-issue-status", args=[issue.pk]), {"status": "resolved"})
        self.assertEqual(response.status_code, 403)


class OverviewTests(LogsApiBase):
    def test_overview_counts_buckets_and_deploys(self):
        for m in (10, 20, 30):
            self.event(m)
        self.event(60 * 30)  # previous period
        self.event(5, kind="deploy", level="info", logger="systemd", unit="fusion-client-backend.service",
                   message="Started Fusion Django Server.")
        for m in range(5):
            self.request_row(m + 1)
        self.request_row(3, status=502)
        LoginAttempt.objects.create(username="x", ip="1.2.3.4", outcome="bad_password")
        self.event(7, level="warning", logger="applications.globals.auth", message="login failed", user="s1")
        data = self.get("logs-overview").json()
        self.assertEqual(data["kpis"]["errors"], {"value": 3, "previous": 1})
        self.assertEqual(data["kpis"]["requests"]["value"], 6)
        self.assertAlmostEqual(data["kpis"]["server_error_rate"]["value"], 1 / 6, places=4)
        self.assertEqual(data["kpis"]["failed_logins"]["value"], 2)
        self.assertEqual(data["bucket_seconds"], 900)
        self.assertEqual(len(data["series"]), 97)  # 24 h of 15-minute buckets, ends included
        self.assertEqual(sum(b["errors"] for b in data["series"]), 3)
        self.assertEqual(sum(b["requests"] for b in data["series"]), 6)
        self.assertEqual(sum(b["server_errors"] for b in data["series"]), 1)
        self.assertEqual(len(data["deploys"]), 1)
        self.assertEqual(data["deploys"][0]["unit"], "fusion-client-backend.service")

    def test_fusion_logging_seen_only_from_json_lines(self):
        self.event(10, logger="stderr", message="[CRITICAL] WORKER TIMEOUT")
        self.event(5, app="sysadmin", logger="api.views")
        self.assertFalse(self.get("logs-overview").json()["fusion_logging_seen"])
        self.event(1, logger="applications.examination.api.views")
        self.assertTrue(self.get("logs-overview").json()["fusion_logging_seen"])

    def test_bucket_sizes(self):
        for hours, size in ((1, 60), (24, 900), (24 * 7, 7200), (24 * 30, 21600)):
            frm = iso(self.now + datetime.timedelta(minutes=5) - datetime.timedelta(hours=hours))
            with self.subTest(hours=hours):
                self.assertEqual(self.get("logs-overview", **{"from": frm}).json()["bucket_seconds"], size)

    def test_app_filter(self):
        self.event(10)
        self.event(10, app="sysadmin", message="other")
        self.assertEqual(self.get("logs-overview", app="sysadmin").json()["kpis"]["errors"]["value"], 1)
        self.assertEqual(self.get("logs-overview", app="fusion,sysadmin").json()["kpis"]["errors"]["value"], 2)


class IssueTests(LogsApiBase):
    def test_issues_list_and_status_change(self):
        busy, quiet = self.issue(count=5), self.issue(count=1, title="ValueError: x", exc_type="ValueError")
        for m, user in ((10, "a"), (20, "b"), (30, "a")):
            self.event(m, issue=busy, user=user)
        self.event(40, issue=quiet, user="c")
        data = self.get("logs-issues", sort="frequent").json()
        self.assertEqual([i["id"] for i in data["results"]], [busy.pk, quiet.pk])
        self.assertEqual(data["results"][0]["count_in_range"], 3)
        self.assertEqual(data["results"][0]["users_hit"], 2)
        self.assertEqual(data["results"][0]["count"], 5)
        self.assertEqual(sum(data["results"][0]["sparkline"]), 3)
        response = self.client.post(reverse("logs-issue-status", args=[busy.pk]), {"status": "resolved"})
        self.assertEqual(response.status_code, 200)
        busy.refresh_from_db()
        self.assertEqual((busy.status, busy.resolved_by, busy.status_changed_by), ("resolved", "op1", "op1"))
        self.assertIsNotNone(busy.resolved_at)
        self.assertEqual([i["id"] for i in self.get("logs-issues").json()["results"]], [quiet.pk])  # default: open
        self.assertEqual(len(self.get("logs-issues", status="resolved").json()["results"]), 1)
        self.client.post(reverse("logs-issue-status", args=[busy.pk]), {"status": "open"})
        busy.refresh_from_db()
        self.assertIsNone(busy.resolved_at)
        bad = self.client.post(reverse("logs-issue-status", args=[busy.pk]), {"status": "deleted"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.post(reverse("logs-issue-status", args=[999]), {"status": "open"}).status_code,
                         404)

    def test_issue_detail_links_request_and_notes_missing_traceback(self):
        issue = self.issue()
        self.event(5, issue=issue, request_id="req-1", status=500, traceback="Traceback ...\nKeyError: 'x'")
        self.event(6, issue=issue, request_id="", status=500, traceback="")
        self.request_row(5, request_id="req-1", status=500, path="/api/x/9/")
        data = self.get("logs-issue", [issue.pk]).json()
        self.assertEqual(data["issue"]["id"], issue.pk)
        first, second = data["occurrences"]
        self.assertEqual(first["request"]["path"], "/api/x/9/")
        self.assertEqual(first["no_traceback_note"], "")
        self.assertIsNone(second["request"])
        self.assertEqual(second["no_traceback_note"],
                         "No traceback recorded: this view handles its own errors without logging them.")
        self.assertEqual(self.get("logs-issue", [999]).status_code, 404)


class EventAndRequestTests(LogsApiBase):
    def test_events_filters_and_search(self):
        self.event(1, exc_type="KeyError", message="KeyError in grades", ip="1.1.1.1")
        self.event(2, level="warning", message="slow", ip="2.2.2.2")
        self.event(3, message="other", ip="1.1.1.1", user="prof1")
        self.assertEqual(self.get("logs-events").json()["count"], 3)
        self.assertEqual(self.get("logs-events", level="error").json()["count"], 2)
        self.assertEqual(self.get("logs-events", ip="1.1.1.1").json()["count"], 2)
        self.assertEqual(self.get("logs-events", q="keyerror").json()["count"], 1)
        self.assertEqual(self.get("logs-events", user="prof1").json()["count"], 1)
        response = self.get("logs-events", export="csv")
        self.assertEqual(response["Content-Type"], "text/csv")
        rows = list(csv.reader(io.StringIO(response.content.decode())))
        self.assertEqual(rows[0][:3], ["time_ist", "app", "level"])
        self.assertEqual(len(rows), 4)

    def test_filters_take_several_values(self):
        self.event(1, ip="1.1.1.1", user="prof1", level="error")
        self.event(2, ip="2.2.2.2", user="prof2", level="warning")
        self.event(3, ip="3.3.3.3", user="prof3", level="info")
        self.assertEqual(self.get("logs-events", ip="1.1.1.1,2.2.2.2").json()["count"], 2)
        self.assertEqual(self.get("logs-events", user="prof1, prof3").json()["count"], 2)
        self.assertEqual(self.get("logs-events", level="warning,info").json()["count"], 2)
        self.request_row(1, status=200, method="GET")
        self.request_row(2, status=404, method="POST")
        self.request_row(3, status=502, method="PUT")
        self.assertEqual(self.get("logs-requests", status="404,5xx").json()["count"], 2)
        self.assertEqual(self.get("logs-requests", method="get,put").json()["count"], 2)
        self.assertEqual(self.get("logs-requests", status="404,abc").status_code, 400)

    def test_requests_summaries(self):
        for m in range(3):
            self.request_row(m + 1, path_pattern="/api/slow/", request_time_ms=3000)
        self.request_row(5, path_pattern="/api/broken/", status=500)
        self.request_row(6, path_pattern="/api/broken/", status=502)
        self.request_row(7, path_pattern="/api/missing/", status=404)
        data = self.get("logs-requests").json()
        self.assertEqual(data["count"], 6)
        self.assertEqual(data["summary"]["slowest"][0]["path_pattern"], "/api/slow/")
        self.assertEqual(data["summary"]["slowest"][0]["p95_ms"], 3000)
        self.assertEqual(data["summary"]["most_5xx"][0], {"path_pattern": "/api/broken/", "count": 2})
        self.assertEqual(data["summary"]["most_4xx"][0], {"path_pattern": "/api/missing/", "count": 1})
        self.assertEqual({s["status"]: s["count"] for s in data["summary"]["statuses"]},
                         {200: 3, 404: 1, 500: 1, 502: 1})
        self.assertEqual(self.get("logs-requests", status="5xx").json()["count"], 2)
        self.assertEqual(self.get("logs-requests", status="404").json()["count"], 1)


@override_settings(LOGS_SERVER_IPS=["172.27.16.216"])
class SecurityTests(LogsApiBase):
    def test_security_failed_logins_excludes_server_ip_and_iam_success(self):
        self.event(1, level="warning", logger="applications.globals.auth", message="login failed",
                   user="21bcs001", ip="203.0.113.5")
        self.event(2, level="warning", logger="backend.auth", app="sysadmin", message="console login failed",
                   user="admin", ip="203.0.113.5")
        LoginAttempt.objects.create(username="21bcs001", ip="172.27.16.216", outcome="bad_password")
        LoginAttempt.objects.create(username="21bcs002", ip="172.27.16.216", outcome="success")
        self.request_row(1, path="/wp-login.php", path_pattern="/wp-login.php", probe=True, ip="198.51.100.7",
                         status=404)
        data = self.get("logs-security").json()
        by_user = {r["username"]: r["count"] for r in data["failed_by_user"]}
        self.assertEqual(by_user, {"21bcs001": 2, "admin": 1})
        by_ip = {r["ip"]: r["count"] for r in data["failed_by_ip"]}
        self.assertEqual(by_ip, {"203.0.113.5": 2})
        self.assertEqual(data["probes"][0]["ip"], "198.51.100.7")
        self.assertEqual(data["top_ips"][0]["ip"], "198.51.100.7")


class ActivityTests(LogsApiBase):
    def test_activity_merges_sources(self):
        BackupRecord.objects.create(db_name="erp", status="success")
        ArchiveLog.objects.create(username="19bcs001", user_type="student", action="alumni",
                                  previous_status="Active", new_status="Alumni", performed_by="op1")
        FacultyStatusChange.objects.create(username="prof1", status="ON_LIEN",
                                           effective_from=datetime.date(2026, 12, 1), changed_by="op1")
        RoleHistory.objects.create(action="assigned", username="prof1", designation="hod_cse",
                                   changed_at=self.now - datetime.timedelta(minutes=3),
                                   recorded_at=self.now, actor="op1", app="fusion_sysadmin")
        RoleHistory.objects.create(action="assigned", username="s1", designation="student",
                                   changed_at=self.now, recorded_at=self.now, app="fusion_sysadmin")
        self.event(4, level="info", logger="backend.auth", app="sysadmin", message="console login ok", user="op1")
        LoginAttempt.objects.create(username="x", ip="1.2.3.4", outcome="bad_password")
        LoginAttempt.objects.create(username="y", ip="1.2.3.4", outcome="success")
        data = self.get("logs-activity").json()
        kinds = {item["kind"] for item in data["results"]}
        self.assertEqual(kinds, {"backup", "archive", "faculty_status", "role", "console_login", "iam_login"})
        self.assertEqual(data["count"], 6)  # student role and IAM success left out
        stamps = [item["ts"] for item in data["results"]]
        self.assertEqual(stamps, sorted(stamps, reverse=True))
        role = next(i for i in data["results"] if i["kind"] == "role")
        self.assertEqual(role["link"], "/RoleManagement/RoleHistory")
        self.assertEqual(role["actor"], "System Admin: op1")
        self.assertEqual(self.get("logs-activity", kind="archive").json()["count"], 1)
        self.assertEqual(self.get("logs-activity", actor="op1").json()["count"], 4)


class TailAndHealthTests(LogsApiBase):
    def test_tail_returns_only_new(self):
        self.event(2, message="first")
        self.request_row(2)
        data = self.get("logs-tail").json()
        self.assertEqual(len(data["items"]), 2)
        cursor = data["cursor"]
        self.assertEqual(self.get("logs-tail", after=cursor).json()["items"], [])
        self.event(0, message="second")
        data = self.get("logs-tail", after=cursor).json()
        self.assertEqual([i["text"] for i in data["items"]], ["second"])
        self.assertEqual(self.get("logs-tail", after="junk").status_code, 400)

    def test_health_collector_age(self):
        data = self.get("logs-health").json()
        self.assertIsNone(data["latest"])
        self.assertIsNone(data["collector_age_seconds"])
        CollectorState.objects.create(name="heartbeat", heartbeat_at=timezone.now() - datetime.timedelta(seconds=90))
        HealthSnapshot.objects.create(ts=self.now - datetime.timedelta(minutes=2),
                                      units={"fusion-sysadmin.service": "active"})
        HealthSnapshot.objects.create(ts=self.now - datetime.timedelta(minutes=1),
                                      units={"fusion-sysadmin.service": "failed"})
        data = self.get("logs-health").json()
        self.assertGreaterEqual(data["collector_age_seconds"], 90)
        self.assertEqual(data["latest"]["units"], {"fusion-sysadmin.service": "failed"})
        self.assertEqual([s["state"] for s in data["timeline"]["fusion-sysadmin.service"]], ["active", "failed"])

    def test_health_carries_audit_state(self):
        HealthSnapshot.objects.create(ts=self.now, units={}, audit={"warn": ["Disk free under 5 GB"]})
        self.assertEqual(self.get("logs-health").json()["latest"]["audit"], {"warn": ["Disk free under 5 GB"]})


class RobustnessTests(LogsApiBase):
    def test_empty_store_and_clamps(self):
        issue_list = ("logs-overview", "logs-issues", "logs-events", "logs-requests", "logs-security",
                      "logs-activity", "logs-tail", "logs-health")
        for name in issue_list:
            with self.subTest(name=name):
                self.assertEqual(self.get(name).status_code, 200)
        for _ in range(3):
            self.event(1)
        data = self.get("logs-events", page_size="10000").json()
        self.assertEqual(data["page_size"], 200)
        self.assertEqual(self.get("logs-events", page_size="0").json()["page_size"], 1)
        self.assertEqual(self.get("logs-events", page="99").json()["results"], [])
        swapped = {"from": self.window["to"], "to": self.window["from"]}
        self.assertEqual(self.get("logs-events", **swapped).status_code, 400)
        self.assertEqual(self.get("logs-events", **{"from": "yesterday"}).status_code, 400)
        self.assertEqual(self.get("logs-events", app="nope").status_code, 400)
        self.assertEqual(self.get("logs-events", page="x").status_code, 400)

    def test_csv_cells_cannot_become_formulas(self):
        self.request_row(1, user_agent='=HYPERLINK("http://evil.example","x")', path="+cmd|' /C calc'!A0")
        self.request_row(2, user_agent="@SUM(1+1)", path="-2+3")
        response = self.get("logs-requests", export="csv")
        rows = list(csv.reader(io.StringIO(response.content.decode())))
        cells = [cell for row in rows[1:] for cell in row]
        self.assertFalse([c for c in cells if c[:1] in ("=", "+", "-", "@")], cells)
        self.assertIn("'=HYPERLINK(\"http://evil.example\",\"x\")", cells)

    def test_csv_cap_sets_truncated_header(self):
        from ..logs import queries
        for m in range(3):
            self.event(m)
        original = queries.CSV_CAP
        queries.CSV_CAP = 2
        try:
            response = self.get("logs-events", export="csv")
        finally:
            queries.CSV_CAP = original
        self.assertEqual(response["X-Truncated"], "1")
        self.assertEqual(len(response.content.decode().strip().splitlines()), 3)
