"""Daily seal email, chain check, archive after a year, audit health.

All data is synthetic; the archive goes to a temporary folder.
"""
import datetime
import gzip
import hashlib
import json
import shutil
import io
import tempfile
from pathlib import Path
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.db.utils import DatabaseError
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

    def test_second_archive_of_a_month_never_overwrites_the_first(self):
        archive_month(2025, 11, dest=str(self.dest))
        first = (self.dest / "fusion-audit-2025-11.jsonl.gz").read_bytes()
        # Left over from an interrupted run: one more row of that month.
        UserAction.objects.using(DB).create(ts=datetime.datetime(2025, 11, 20, tzinfo=IST), app="fusion",
                                            kind="login", user="x", source_cursor="late")
        result = archive_month(2025, 11, dest=str(self.dest))
        self.assertEqual((result["written"], result["deleted"]), (True, 1))
        self.assertEqual((self.dest / "fusion-audit-2025-11.jsonl.gz").read_bytes(), first)
        self.assertIn("2025-11", (self.dest / "chain-2025-11.txt").read_text())
        self.assertIn(self.old[-1].hash, (self.dest / "chain-2025-11.txt").read_text())
        self.assertTrue((self.dest / "user-actions-2025-11-part2.jsonl.gz").exists())
        self.assertFalse((self.dest / "fusion-audit-2025-11-part2.jsonl.gz").exists())  # nothing to write

    def test_hung_copy_deletes_nothing(self):
        with mock.patch.object(audit_source, "_copy_command", return_value=["sleep", "5"]), \
             override_settings(AUDIT_ARCHIVE_TIMEOUT=1):
            result = archive_month(2025, 11, dest=str(self.dest))
        self.assertFalse(result["written"])
        self.assertIn("did not finish", result["error"])
        self.assertEqual(AuditChange.objects.using(DB).count(), 3)

    def test_failed_delete_deletes_nothing(self):
        real = audit_source._delete_ids

        def flaky(model, ids):
            if model is UserAction:  # AuditChange rows are already deleted by now
                raise DatabaseError("connection lost")
            return real(model, ids)

        with mock.patch.object(audit_source, "_delete_ids", side_effect=flaky):
            result = archive_month(2025, 11, dest=str(self.dest))
        self.assertIn("connection lost", result["error"])
        self.assertEqual(AuditChange.objects.using(DB).count(), 3)
        self.assertEqual(UserAction.objects.using(DB).count(), 1)

    def test_archive_takes_a_gapless_prefix_of_the_chain(self):
        # A late-committing November row got an id above a December row.
        late = add_change(datetime.datetime(2025, 11, 30, 23, 59, tzinfo=IST))[0]
        archive_month(2025, 11, dest=str(self.dest))
        left = list(AuditChange.objects.using(DB).order_by("id").values_list("id", flat=True))
        self.assertEqual(left, [self.kept[0].id, late.id])  # the late row waits for December's archive
        self.assertIsNone(audit_source.verify_chain(since_id=self.kept[0].id))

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
             mock.patch.object(audit_source, "_uncovered", return_value=["new_table"]), \
             mock.patch.object(audit_source, "_installed", return_value=True), \
             mock.patch.object(audit_source, "_staging_backlog", return_value=(0, None)):
            health = audit_health()
        self.assertEqual(health["chain_broken_at"], 7)
        self.assertEqual(health["uncovered"], ["new_table"])
        self.assertEqual(health["last_seal"], {"day": "2026-12-15", "emailed": False, "error": "smtp down"})
        warn = " ".join(health["warn"])
        for text in ("chain", "NAS not mounted", "seal", "new_table", "over 2 GB", "under 5 GB"):
            self.assertIn(text, warn)

    def healthy(self, **overrides):
        probes = {"_table_bytes": 1024, "_free_bytes": 100 * 1024 ** 3, "_uncovered": [],
                  "_installed": True, "_staging_backlog": (0, None)}
        probes.update(overrides)
        with mock.patch.multiple(audit_source, **{k: mock.Mock(return_value=v) for k, v in probes.items()}):
            return audit_health()

    def test_healthy_has_no_warnings(self):
        self.assertEqual(self.healthy()["warn"], [])

    def test_not_installed_is_a_warning(self):
        health = self.healthy(_installed=False)
        self.assertIn("not installed", " ".join(health["warn"]))
        self.assertFalse(health["installed"])

    def test_copy_backlog_is_a_warning(self):
        health = self.healthy(_staging_backlog=(5400, 25 * 60))
        self.assertEqual(health["backlog"], {"rows": 5400, "oldest_seconds": 1500})
        self.assertIn("5400 changes waiting", " ".join(health["warn"]))
        self.assertEqual(self.healthy(_staging_backlog=(40, 20))["warn"], [])

    def test_seal_mismatch_is_red(self):
        CollectorState.objects.using(DB).create(name="audit_chain", position={"seal_broken": "2026-12-15"})
        health = self.healthy()
        self.assertEqual(health["seal_broken"], "2026-12-15")
        self.assertIn("15-12-2026", health["warn"][0])

    def test_collector_verifies_and_marks_a_broken_chain(self):
        rows = add_change(timezone.now(), n=3)
        AuditChange.objects.using(DB).filter(pk=rows[1].pk).update(actor="someone-else")
        collector = Collector(sources=[], unit_runner=lambda *a, **k: None)
        collector.verify_audit()
        state = CollectorState.objects.using(DB).get(name="audit_chain").position
        self.assertEqual(state["broken_at"], rows[1].id)

    def test_rewritten_sealed_rows_are_caught_by_the_seal(self):
        rows = add_change(datetime.datetime(2026, 12, 15, 10, 0, tzinfo=IST), n=3)
        seal_day(datetime.date(2026, 12, 15), send=lambda *a, **k: None)
        # Someone edits a sealed row and recomputes every later hash: the chain alone still checks out.
        prev = rows[0].hash
        for row in rows[1:]:
            row.actor = "someone-else" if row.id == rows[1].id else row.actor
            row.prev_hash = prev
            row.hash = link(prev, row)
            row.save(using=DB)
            prev = row.hash
        self.assertIsNone(audit_source.verify_chain())
        Collector(sources=[], unit_runner=lambda *a, **k: None).verify_audit()
        state = CollectorState.objects.using(DB).get(name="audit_chain").position
        self.assertEqual(state["seal_broken"], "2026-12-15")

    def test_seal_check_skips_archived_days(self):
        add_change(datetime.datetime(2026, 12, 15, 10, 0, tzinfo=IST), n=2)
        seal_day(datetime.date(2026, 12, 15), send=lambda *a, **k: None)
        AuditChange.objects.using(DB).all().delete()  # as the archive does
        add_change(datetime.datetime(2026, 12, 16, 10, 0, tzinfo=IST))
        self.assertIsNone(audit_source.check_seals())

    def test_audit_verify_command_compares_the_emailed_hash(self):
        rows = add_change(datetime.datetime(2026, 12, 15, 10, 0, tzinfo=IST), n=2)
        out = io.StringIO()
        call_command("audit_verify", "--full", "--day", "15-12-2026", "--hash", rows[-1].hash, stdout=out)
        self.assertIn("matches", out.getvalue())
        with self.assertRaises(SystemExit):
            call_command("audit_verify", "--day", "15-12-2026", "--hash", "0" * 64, stdout=io.StringIO(),
                         stderr=io.StringIO())

    @override_settings(AUDIT_SEAL_EMAIL="audit@example.org")
    def test_collector_seals_the_finished_day_and_retries_a_failed_email(self):
        add_change(datetime.datetime(2026, 12, 15, 23, 58, tzinfo=IST))
        clock = [datetime.datetime(2026, 12, 15, 23, 59, tzinfo=IST)]
        collector = Collector(sources=[], unit_runner=lambda *a, **k: None, now=lambda: clock[0])
        collector.seal_if_due()
        self.assertEqual(len(mail.outbox), 0)  # the 15th is not over yet
        clock[0] = datetime.datetime(2026, 12, 16, 0, 5, tzinfo=IST)
        collector.seal_if_due()
        self.assertEqual(len(mail.outbox), 0)  # waits until 00:10 so the day's last rows are copied
        clock[0] = datetime.datetime(2026, 12, 16, 0, 15, tzinfo=IST)
        with mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("smtp down")):
            collector.seal_if_due()
        self.assertEqual(len(mail.outbox), 0)
        collector.seal_if_due()  # too soon to retry
        self.assertEqual(len(mail.outbox), 0)
        clock[0] = datetime.datetime(2026, 12, 16, 0, 50, tzinfo=IST)
        collector.seal_if_due()
        collector.seal_if_due()
        [message] = mail.outbox
        self.assertIn("15-12-2026: 1 changes", message.subject)  # includes the 23:58 row

    def test_suppressed_count_reads_journald_lines(self):
        out = ("Suppressed 120 messages from fusion-client-backend.service\n"
               "Suppressed 3 messages from fusion-sysadmin.service\n"
               "Suppressed 9 messages from cron.service\n")
        runner = mock.Mock(return_value=mock.Mock(stdout=out))
        self.assertEqual(suppressed_count(runner=runner), 123)
