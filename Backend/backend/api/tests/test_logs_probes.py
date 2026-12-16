"""Health probes: unit states and the two backup lights."""
import datetime
import os
import subprocess
import tempfile

from django.test import SimpleTestCase, TestCase

from api.logs import probes

from ..models import BackupRecord

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


class UnitStateTests(SimpleTestCase):
    def test_unit_states_maps_output(self):
        replies = {"a.service": (0, "active\n"), "b.service": (3, "failed\n"),
                   "c.service": (4, "weird\n"), "d.service": (3, "inactive\n")}

        def runner(argv, **kwargs):
            code, out = replies[argv[-1]]
            return subprocess.CompletedProcess(argv, code, stdout=out, stderr="")

        self.assertEqual(probes.unit_states(list(replies), runner=runner),
                         {"a.service": "active", "b.service": "failed",
                          "c.service": "unknown", "d.service": "inactive"})

    def test_missing_systemctl_is_unknown(self):
        def runner(argv, **kwargs):
            raise FileNotFoundError("systemctl")

        self.assertEqual(probes.unit_states(["a.service"], runner=runner), {"a.service": "unknown"})


GOOD_RUN = """2026-12-15 00:00:01 Starting backup: fusion_2026-12-15.dump
2026-12-15 00:00:02 Creating PostgreSQL custom-format backup...
2026-12-15 00:03:00 Local backup successful.
2026-12-15 00:03:01 Copying backup to Dell...
2026-12-15 00:04:00 Dell backup verified successfully.
2026-12-15 00:04:01 Automatic-backup retention cleanup completed.
"""


class NightlyBackupTests(SimpleTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "backup.log")
        self.now = datetime.datetime(2026, 12, 15, 10, 0, tzinfo=IST)

    def tearDown(self):
        self.dir.cleanup()

    def state(self, text, now=None):
        with open(self.path, "w") as f:
            f.write(text)
        return probes.nightly_backup(self.path, now=now or self.now)

    def test_nightly_backup_states(self):
        ok = self.state("2026-12-14 00:00:01 Starting backup: old\n2026-12-14 00:00:02 ERROR: x\n" + GOOD_RUN)
        self.assertEqual(ok["state"], "ok")
        self.assertEqual(ok["at"], datetime.datetime(2026, 12, 15, 0, 0, 1, tzinfo=IST))
        local = self.state(GOOD_RUN.split("Copying")[0].rsplit("\n", 1)[0] + "\n"
                           "2026-12-15 00:03:02 WARNING: Dell backup share is not mounted.\n"
                           "2026-12-15 00:03:02 Local backup retained.\n")
        self.assertEqual(local["state"], "local_only")
        failed = self.state("2026-12-15 00:00:01 Starting backup: x\n"
                            "2026-12-15 00:00:05 ERROR: PostgreSQL backup failed.\n")
        self.assertEqual(failed["state"], "failed")
        stale = self.state(GOOD_RUN, now=datetime.datetime(2026, 12, 16, 6, 0, tzinfo=IST))
        self.assertEqual(stale["state"], "failed")

    def test_concurrent_run_notice_does_not_fail_a_good_run(self):
        result = self.state(GOOD_RUN + "2026-12-15 00:00:30 ERROR: Another backup is already running.\n")
        self.assertEqual(result["state"], "ok")

    def test_missing_or_empty_log_is_unknown(self):
        self.assertEqual(probes.nightly_backup(self.path + ".none", now=self.now),
                         {"at": None, "state": "unknown"})
        self.assertEqual(self.state("")["state"], "unknown")


class SysadminBackupTests(TestCase):
    databases = {"default", "system_db"}

    def test_latest_success_and_staleness(self):
        self.assertEqual(probes.sysadmin_backup(), (None, False))
        BackupRecord.objects.create(db_name="erp", status="failed")
        rec = BackupRecord.objects.create(db_name="erp", status="success")
        at, ok = probes.sysadmin_backup(now=rec.created_at + datetime.timedelta(hours=1))
        self.assertEqual(at, rec.created_at)
        self.assertTrue(ok)
        _, ok = probes.sysadmin_backup(now=rec.created_at + datetime.timedelta(hours=27))
        self.assertFalse(ok)

    def test_disk_and_db_sizes(self):
        free, total = probes.disk()
        self.assertGreater(total, 0)
        from django.db import connection
        sizes = probes.db_sizes()
        if connection.vendor == "postgresql":
            self.assertTrue(all(size > 0 for size in sizes))
        else:
            self.assertEqual(sizes, (None, None))
