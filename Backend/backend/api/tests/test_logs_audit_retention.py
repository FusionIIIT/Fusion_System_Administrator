"""Daily seal email, chain check, archive after a year, audit health.

All data is synthetic; the archive goes to a temporary folder.
"""
import datetime
import gzip
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from ..logs import audit_source
from ..logs.audit_source import (archive_due, archive_month, audit_health, link, seal_day,
                                 suppressed_count)
from ..logs.collector import Collector
from ..logs.probes import IST
from ..models import AuditChange, AuditSeal, CollectorState, UserAction

DB = "system_db"


def add_change(at, n=1, actor="fac1"):
    """Append n chained AuditChange rows at time `at`."""
    prev = AuditChange.objects.using(DB).order_by("-id").values_list("hash", flat=True).first() or ""
    rows = []
    for i in range(n):
        values = {"staging_id": AuditChange.objects.using(DB).count() + i + 1, "at": at,
                  "tbl": "examination_student_grades", "op": "U", "record_pk": str(i),
                  "changes": {"grade": ["B", "A"]}, "actor": actor, "role": "instructor",
                  "role_verified": True, "request_id": "r", "app": "fusion_web", "db_user": "fusion",
                  "client_addr": None, "txid": 100 + i}
        digest = link(prev, values)
        rows.append(AuditChange.objects.using(DB).create(**values, prev_hash=prev, hash=digest))
        prev = digest
    return rows


def add_action(ts, cursor):
    return UserAction.objects.using(DB).create(ts=ts, app="fusion", kind="write", user="fac1",
                                               source_cursor=cursor)


@override_settings(AUDIT_SEAL_EMAIL="audit@example.org")
class SealTests(TestCase):
    databases = {"default", "system_db"}

    def test_seal_emails_once_with_counts_and_hash(self):
        day = datetime.date(2026, 12, 15)
        rows = add_change(datetime.datetime(2026, 12, 15, 10, 0, tzinfo=IST), n=3)
        seal = seal_day(day)
        self.assertEqual((seal.count, seal.first_id, seal.last_id, seal.hash),
                         (3, rows[0].id, rows[-1].id, rows[-1].hash))
        self.assertIsNotNone(seal.emailed_at)
        [message] = mail.outbox
        self.assertEqual(message.to, ["audit@example.org"])
        self.assertEqual(message.subject, "Fusion audit seal 15-12-2026: 3 changes")
        self.assertIn(rows[-1].hash, message.body)
        seal_day(day)
        self.assertEqual(len(mail.outbox), 1)

    def test_rows_outside_the_ist_day_are_not_counted(self):
        add_change(datetime.datetime(2026, 12, 14, 23, 59, tzinfo=IST))
        add_change(datetime.datetime(2026, 12, 16, 0, 1, tzinfo=IST))
        self.assertEqual(seal_day(datetime.date(2026, 12, 15)).count, 0)

    def test_send_failure_is_recorded(self):
        def boom(*args, **kwargs):
            raise OSError("smtp down")
        seal = seal_day(datetime.date(2026, 12, 15), send=boom)
        self.assertIsNone(seal.emailed_at)
        self.assertIn("smtp down", seal.email_error)

    @override_settings(AUDIT_SEAL_EMAIL="")
    def test_no_recipient_is_an_error_not_a_crash(self):
        seal = seal_day(datetime.date(2026, 12, 15))
        self.assertIn("AUDIT_SEAL_EMAIL", seal.email_error)


class ArchiveTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        self.dest = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dest, ignore_errors=True)
        self.old = add_change(datetime.datetime(2025, 11, 10, 12, 0, tzinfo=IST), n=2)
        self.kept = add_change(datetime.datetime(2025, 12, 2, 12, 0, tzinfo=IST))
        add_action(datetime.datetime(2025, 11, 10, 12, 0, tzinfo=IST), "a1")

    def test_archive_writes_verified_files_then_deletes(self):
        result = archive_month(2025, 11, dest=str(self.dest))
        self.assertEqual(result, {"written": True, "deleted": 3, "error": ""})
        gz = self.dest / "fusion-audit-2025-11.jsonl.gz"
        lines = gzip.decompress(gz.read_bytes()).decode().splitlines()
        self.assertEqual([json.loads(line)["hash"] for line in lines], [r.hash for r in self.old])
        recorded = (self.dest / "fusion-audit-2025-11.jsonl.gz.sha256").read_text().split()[0]
        self.assertEqual(recorded, hashlib.sha256(gz.read_bytes()).hexdigest())
        self.assertTrue((self.dest / "user-actions-2025-11.jsonl.gz").exists())
        self.assertIn(self.old[-1].hash, (self.dest / "chain-2025-11.txt").read_text())
        self.assertEqual(list(AuditChange.objects.using(DB).values_list("id", flat=True)), [self.kept[0].id])
        self.assertEqual(UserAction.objects.using(DB).count(), 0)

    def test_missing_destination_deletes_nothing(self):
        result = archive_month(2025, 11, dest=str(self.dest / "not-mounted"))
        self.assertFalse(result["written"])
        self.assertTrue(result["error"])
        self.assertEqual(AuditChange.objects.using(DB).count(), 3)
        self.assertEqual(UserAction.objects.using(DB).count(), 1)

    @override_settings(AUDIT_RETENTION_DAYS=365)
    def test_archive_due_by_age_and_early_when_disk_low(self):
        now = datetime.datetime(2026, 12, 16, 12, 0, tzinfo=IST)
        self.assertEqual(archive_due(now, free_bytes=50 * 1024 ** 3), [(2025, 11)])
        # Under 3 GB free the oldest remaining month goes early, even inside the year.
        self.assertEqual(archive_due(now, free_bytes=2 * 1024 ** 3), [(2025, 11), (2025, 12)])
        self.assertEqual(archive_due(now.replace(year=2026, month=1), free_bytes=50 * 1024 ** 3), [])

    @override_settings(LOGS_RETENTION_DAYS=30)
    def test_purge_leaves_audit_rows_alone(self):
        Collector(sources=[], unit_runner=lambda *a, **k: None).purge()
        self.assertEqual(AuditChange.objects.using(DB).count(), 3)
        self.assertEqual(UserAction.objects.using(DB).count(), 1)


class HealthAndCollectorTests(TestCase):
    databases = {"default", "system_db"}

    def test_health_warns_for_each_problem(self):
        CollectorState.objects.using(DB).create(name="audit_chain", position={"broken_at": 7})
        CollectorState.objects.using(DB).create(name="audit_archive", position={"error": "NAS not mounted"})
        AuditSeal.objects.using(DB).create(day=datetime.date(2026, 12, 15), email_error="smtp down")
        with mock.patch.object(audit_source, "_table_bytes", return_value=3 * 1024 ** 3), \
             mock.patch.object(audit_source, "_free_bytes", return_value=4 * 1024 ** 3), \
             mock.patch.object(audit_source, "_uncovered", return_value=["new_table"]):
            health = audit_health()
        self.assertEqual(health["chain_broken_at"], 7)
        self.assertEqual(health["uncovered"], ["new_table"])
        self.assertEqual(health["last_seal"], {"day": "2026-12-15", "emailed": False, "error": "smtp down"})
        warn = " ".join(health["warn"])
        for text in ("chain", "NAS not mounted", "seal", "new_table", "over 2 GB", "under 5 GB"):
            self.assertIn(text, warn)

    def test_healthy_has_no_warnings(self):
        with mock.patch.object(audit_source, "_table_bytes", return_value=1024), \
             mock.patch.object(audit_source, "_free_bytes", return_value=100 * 1024 ** 3), \
             mock.patch.object(audit_source, "_uncovered", return_value=[]):
            self.assertEqual(audit_health()["warn"], [])

    def test_collector_verifies_and_marks_a_broken_chain(self):
        rows = add_change(timezone.now(), n=3)
        AuditChange.objects.using(DB).filter(pk=rows[1].pk).update(actor="someone-else")
        collector = Collector(sources=[], unit_runner=lambda *a, **k: None)
        collector.verify_audit()
        state = CollectorState.objects.using(DB).get(name="audit_chain").position
        self.assertEqual(state["broken_at"], rows[1].id)

    @override_settings(AUDIT_SEAL_EMAIL="audit@example.org")
    def test_collector_seals_after_2355_ist_once(self):
        clock = [datetime.datetime(2026, 12, 15, 23, 50, tzinfo=IST)]
        collector = Collector(sources=[], unit_runner=lambda *a, **k: None, now=lambda: clock[0])
        collector.seal_if_due()
        self.assertEqual(len(mail.outbox), 0)
        clock[0] = datetime.datetime(2026, 12, 15, 23, 56, tzinfo=IST)
        collector.seal_if_due()
        collector.seal_if_due()
        self.assertEqual(len(mail.outbox), 1)

    def test_suppressed_count_reads_journald_lines(self):
        out = ("Suppressed 120 messages from fusion-client-backend.service\n"
               "Suppressed 3 messages from fusion-sysadmin.service\n"
               "Suppressed 9 messages from cron.service\n")
        runner = mock.Mock(return_value=mock.Mock(stdout=out))
        self.assertEqual(suppressed_count(runner=runner), 123)
