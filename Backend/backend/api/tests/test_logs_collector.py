"""The collector loop: ingest, save positions, heartbeat, health, retention."""
import datetime
import subprocess

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from api.logs.collector import Collector
from api.logs.parse import parse_journal_entry
from api.logs.ingest import ingest_events
from api.logs.sources import SourceError

from ..models import CollectorState, HealthSnapshot, LogEvent, LogIssue, RequestLog
from .logs_helpers import json_entry, journal, nginx_lines, traceback_text, unit_apps


class FakeSource:
    """Serves a fixed list of items and honours its position, like a real source."""

    def __init__(self, name, kind, items, fail=False):
        self.name, self.kind, self.items, self.fail = name, kind, items, fail

    def read(self, position):
        if self.fail:
            raise SourceError("journalctl exited 1")
        start = position.get("i", 0)
        return self.items[start:], {"i": len(self.items)}


def no_units(argv, **kwargs):
    return subprocess.CompletedProcess(argv, 3, stdout="inactive\n", stderr="")


def fixture_sources(fail_journal=False):
    entries = journal("journal_fusion.jsonl") + journal("journal_sysadmin.jsonl")
    return [FakeSource("journal", "journal", entries, fail=fail_journal),
            FakeSource("nginx", "nginx", nginx_lines())]


@override_settings(LOGS_NIGHTLY_BACKUP_LOG="/nonexistent/backup.log")
class CollectorTests(TestCase):
    databases = {"default", "system_db"}

    def test_collector_once_ingests_and_saves_positions(self):
        Collector(sources=fixture_sources(), unit_runner=no_units).run_once()
        # fusion: JSON error, gunicorn CRITICAL, deploy marker; sysadmin: login ok, login failed
        self.assertEqual(LogEvent.objects.count(), 5)
        self.assertEqual(RequestLog.objects.count(), 3)
        self.assertEqual(CollectorState.objects.get(name="journal").position, {"i": 7})
        self.assertEqual(CollectorState.objects.get(name="nginx").position, {"i": 3})
        self.assertIsNotNone(CollectorState.objects.get(name="heartbeat").heartbeat_at)
        snap = HealthSnapshot.objects.get()
        self.assertEqual(snap.units["fusion-client-backend.service"], "inactive")
        self.assertEqual(snap.nightly_backup_state, "unknown")
        self.assertGreater(snap.disk_total_bytes, 0)

    def test_restart_resumes_without_duplicates(self):
        Collector(sources=fixture_sources(), unit_runner=no_units).run_once()
        # A new process: fresh sources, positions come from the database.
        Collector(sources=fixture_sources(), unit_runner=no_units).run_once()
        self.assertEqual(LogEvent.objects.count(), 5)
        self.assertEqual(RequestLog.objects.count(), 3)
        # Even a source that forgot its position re-reads without duplicating rows.
        CollectorState.objects.filter(name__in=["journal", "nginx"]).delete()
        Collector(sources=fixture_sources(), unit_runner=no_units).run_once()
        self.assertEqual(LogEvent.objects.count(), 5)
        self.assertEqual(RequestLog.objects.count(), 3)

    def test_source_failure_does_not_stop_others(self):
        collector = Collector(sources=fixture_sources(fail_journal=True), unit_runner=no_units)
        with self.assertLogs("api.logs.collector", "ERROR"):
            collector.run_once()
        self.assertEqual(LogEvent.objects.count(), 0)
        self.assertEqual(RequestLog.objects.count(), 3)
        self.assertFalse(CollectorState.objects.filter(name="journal").exists())

    def test_failing_source_backs_off(self):
        source = FakeSource("journal", "journal", [], fail=True)
        collector = Collector(sources=[source], unit_runner=no_units)
        with self.assertLogs("api.logs.collector", "ERROR") as logs:
            collector.run_once()
            collector.run_once()  # inside the back-off window: not retried, not logged again
        self.assertEqual(len(logs.records), 1)

    def test_health_snapshot_once_a_minute(self):
        clock = [timezone.now()]
        collector = Collector(sources=[], unit_runner=no_units, now=lambda: clock[0])
        collector.run_once()
        clock[0] += datetime.timedelta(seconds=30)
        collector.run_once()
        self.assertEqual(HealthSnapshot.objects.count(), 1)
        clock[0] += datetime.timedelta(seconds=31)
        collector.run_once()
        self.assertEqual(HealthSnapshot.objects.count(), 2)

    def test_retention_purges_old_rows(self):
        now = timezone.now()
        units = unit_apps()
        old = now - datetime.timedelta(days=31)
        young = now - datetime.timedelta(days=29)
        rows = [parse_journal_entry(json_entry(f"c{i}", int(ts.timestamp() * 1e6),
                                               exc_type="KeyError", traceback=traceback_text()), units)
                for i, ts in enumerate([old, old, young])]
        ingest_events(rows)
        RequestLog.objects.create(ts=old, app="fusion", line_key="old")
        RequestLog.objects.create(ts=young, app="fusion", line_key="young")
        HealthSnapshot.objects.create(ts=old)
        Collector(sources=[], unit_runner=no_units, now=lambda: now).purge()
        self.assertEqual(LogEvent.objects.count(), 1)
        self.assertEqual(list(RequestLog.objects.values_list("line_key", flat=True)), ["young"])
        self.assertEqual(HealthSnapshot.objects.filter(ts__lt=now - datetime.timedelta(days=30)).count(), 0)
        self.assertEqual(LogIssue.objects.get().count, 3)  # totals untouched

    def test_command_once(self):
        from unittest import mock
        # The per-round reconnect would close the test's own transaction on PostgreSQL.
        with mock.patch("api.logs.collector.build_sources", return_value=fixture_sources()), \
                mock.patch("api.logs.collector.default_unit_runner", no_units), \
                mock.patch("api.management.commands.run_log_collector.close_old_connections"):
            call_command("run_log_collector", "--once", "--lock-file", "/tmp/.log-collector-test.lock")
        self.assertEqual(RequestLog.objects.count(), 3)
