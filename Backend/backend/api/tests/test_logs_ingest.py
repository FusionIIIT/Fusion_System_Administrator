"""Ingest stores rows once, groups errors into issues and reopens resolved ones."""
import datetime

from django.test import TestCase
from django.utils import timezone

from api.logs.ingest import ingest_events, ingest_requests
from api.logs.parse import parse_journal_entry, parse_nginx_line

from ..models import LogEvent, LogIssue, RequestLog
from .logs_helpers import json_entry, journal, nginx_lines, traceback_text, unit_apps


def error_rows(n, start=0, base_us=1797393600000000, **fields):
    units = unit_apps()
    fields.setdefault("exc_type", "KeyError")
    fields.setdefault("traceback", traceback_text())
    return [parse_journal_entry(json_entry(f"c{start + i}", base_us + (start + i) * 1000000, **fields), units)
            for i in range(n)]


class IngestTests(TestCase):
    databases = {"default", "system_db"}

    def test_ingest_groups_and_reopens(self):
        self.assertEqual(ingest_events(error_rows(3)), 3)
        issue = LogIssue.objects.get()
        self.assertEqual(issue.count, 3)
        self.assertEqual(LogEvent.objects.filter(issue=issue).count(), 3)
        self.assertEqual(issue.first_seen, datetime.datetime(2026, 12, 16, 4, 0, tzinfo=datetime.timezone.utc))
        self.assertEqual(issue.last_seen, issue.first_seen + datetime.timedelta(seconds=2))
        self.assertEqual(issue.culprit, "applications/examination/api/views.py:submit_grades")

        issue.status, issue.resolved_at, issue.resolved_by = "resolved", issue.last_seen, "op1"
        issue.save()
        ingest_events(error_rows(1, start=3))
        issue.refresh_from_db()
        self.assertEqual(issue.status, "open")
        self.assertEqual(issue.count, 4)
        self.assertIsNone(issue.resolved_at)

        issue.status = "ignored"
        issue.save()
        ingest_events(error_rows(1, start=4))
        issue.refresh_from_db()
        self.assertEqual(issue.status, "ignored")
        self.assertEqual(issue.count, 5)

    def test_late_old_line_does_not_reopen(self):
        ingest_events(error_rows(1, start=10))
        issue = LogIssue.objects.get()
        issue.status, issue.resolved_at = "resolved", issue.last_seen + datetime.timedelta(hours=1)
        issue.save()
        ingest_events(error_rows(1, start=0))  # older than the resolution
        issue.refresh_from_db()
        self.assertEqual(issue.status, "resolved")

    def test_ingest_is_idempotent(self):
        rows = error_rows(2) + [parse_journal_entry(e, unit_apps()) for e in journal("journal_fusion.jsonl")]
        rows = [r for r in rows if r]
        first = ingest_events(rows)
        self.assertEqual(ingest_events(rows), 0)
        self.assertEqual(LogEvent.objects.count(), first)
        self.assertEqual(LogIssue.objects.get(culprit__endswith="submit_grades").count, 3)
        reqs = [parse_nginx_line(line) for line in nginx_lines()]
        self.assertEqual(ingest_requests(reqs), 3)
        self.assertEqual(ingest_requests(reqs), 0)
        self.assertEqual(RequestLog.objects.count(), 3)

    def test_warnings_and_deploys_make_no_issue(self):
        rows = [parse_journal_entry(e, unit_apps()) for e in journal("journal_sysadmin.jsonl")]
        rows += [parse_journal_entry(journal("journal_fusion.jsonl")[3], unit_apps())]
        ingest_events([r for r in rows if r])
        self.assertEqual(LogIssue.objects.count(), 0)
        self.assertEqual(LogEvent.objects.filter(kind="deploy").count(), 1)

    def test_ingest_masks_secrets_in_traceback_and_path(self):
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlX19fXw"
        tb = traceback_text(exc="ValueError: password=hunter2 Authorization: Bearer abcdefghijklmnopqrstu")
        rows = error_rows(1, exc_type="ValueError", traceback=tb,
                          message=f"failed with token={jwt} and password=hunter2",
                          path="/api/x/?token=abc&page=1")
        # A row that bypassed the app's formatter (raw values) is masked at ingest too.
        raw = dict(rows[0], source_cursor="raw-1", message="otp=998877 leaked",
                   path="/api/y/?otp=998877", traceback=tb)
        ingest_events(rows + [raw])
        for event in LogEvent.objects.all():
            blob = " ".join([event.message, event.path, event.traceback])
            for secret in ("hunter2", "abc&", jwt, "abcdefghijklmnopqrstu", "998877"):
                self.assertNotIn(secret, blob)
        for issue in LogIssue.objects.all():
            self.assertNotIn("hunter2", issue.title)

    def test_long_values_are_trimmed_to_fit(self):
        rows = error_rows(1, message="m" * 5000, path="/" + "p" * 5000, user="u" * 400)
        ingest_events(rows)
        event = LogEvent.objects.get()
        self.assertEqual(len(event.message), 2000)
        self.assertEqual(len(event.user), 150)
        self.assertLessEqual(len(event.path_pattern), 500)

    def test_empty_input(self):
        self.assertEqual(ingest_events([]), 0)
        self.assertEqual(ingest_requests([]), 0)
        self.assertEqual(ingest_events([None]), 0)
