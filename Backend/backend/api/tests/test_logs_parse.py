"""Journal and nginx lines become rows; identical errors share a fingerprint."""
import datetime

from django.test import SimpleTestCase

from api.logs.parse import fingerprint, parse_journal_entry, parse_nginx_line

from .logs_helpers import journal, nginx_lines, traceback_text, unit_apps


class ParseJournalTests(SimpleTestCase):
    def setUp(self):
        self.units = unit_apps()
        self.fusion = journal("journal_fusion.jsonl")

    def test_parse_fusion_json_error(self):
        row = parse_journal_entry(self.fusion[0], self.units)
        self.assertEqual(row["app"], "fusion")
        self.assertEqual(row["unit"], "fusion-client-backend.service")
        self.assertEqual(row["level"], "error")
        self.assertEqual(row["kind"], "log")
        self.assertEqual(row["logger"], "django.request")
        self.assertEqual(row["method"], "POST")
        self.assertEqual(row["path"], "/api/examination/submit/?page=1")
        self.assertEqual(row["path_pattern"], "/api/examination/submit/")
        self.assertEqual(row["status"], 500)
        self.assertEqual(row["user"], "prof1")
        self.assertEqual(row["ip"], "10.17.8.160")
        self.assertEqual(row["request_id"], "req-abc-1")
        self.assertEqual(row["exc_type"], "KeyError")
        self.assertIn("submit_grades", row["traceback"])
        self.assertEqual(row["source_cursor"], "s=1;i=1")
        self.assertEqual(row["ts"], datetime.datetime(2026, 12, 16, 4, 0, tzinfo=datetime.timezone.utc))

    def test_parse_journal_entry_handles_plain_and_broken_lines(self):
        timeout = parse_journal_entry(self.fusion[1], self.units)
        self.assertEqual(timeout["level"], "error")
        self.assertEqual(timeout["logger"], "stderr")
        self.assertIn("WORKER TIMEOUT", timeout["message"])
        self.assertIsNone(parse_journal_entry(self.fusion[2], self.units))  # plain info: not stored
        half = dict(self.fusion[0], __CURSOR="s=1;i=9", MESSAGE='{"ts": "2026-12-16T05:00:00Z", "level": "error", "mess')
        row = parse_journal_entry(half, self.units)
        self.assertIsNotNone(row)
        self.assertEqual(row["logger"], "stderr")
        self.assertEqual(row["level"], "error")
        as_bytes = dict(self.fusion[1], __CURSOR="s=1;i=10",
                        MESSAGE=list("[CRITICAL] bad \xff".encode("latin-1")))
        self.assertIn("[CRITICAL] bad", parse_journal_entry(as_bytes, self.units)["message"])
        self.assertIsNone(parse_journal_entry({"__CURSOR": "x"}, self.units))
        self.assertIsNone(parse_journal_entry(dict(self.fusion[1], _SYSTEMD_UNIT="cron.service"), self.units))

    def test_priority_sets_level_for_plain_lines(self):
        entry = dict(self.fusion[2], PRIORITY="3", MESSAGE="something failed")
        self.assertEqual(parse_journal_entry(entry, self.units)["level"], "error")
        entry = dict(self.fusion[2], PRIORITY="4", MESSAGE="careful")
        self.assertEqual(parse_journal_entry(entry, self.units)["level"], "warning")

    def test_parse_deploy_marker(self):
        row = parse_journal_entry(self.fusion[3], self.units)
        self.assertEqual(row["kind"], "deploy")
        self.assertEqual(row["unit"], "fusion-client-backend.service")
        self.assertEqual(row["app"], "fusion")
        sched = dict(self.fusion[3], UNIT="fusion-backup-scheduler.service")
        self.assertEqual(parse_journal_entry(sched, self.units)["kind"], "service")

    def test_console_login_info_is_kept_but_other_info_is_not(self):
        rows = [parse_journal_entry(e, self.units) for e in journal("journal_sysadmin.jsonl")]
        self.assertEqual(rows[0]["message"], "console login ok")
        self.assertEqual(rows[0]["user"], "op1")
        self.assertEqual(rows[1]["level"], "warning")
        self.assertIsNone(rows[2])


class ParseNginxTests(SimpleTestCase):
    def test_parse_nginx_line(self):
        first, probe, sysadmin = [parse_nginx_line(line) for line in nginx_lines()]
        self.assertEqual(first["request_time_ms"], 1234)
        self.assertEqual(first["upstream_time_ms"], 1200)
        self.assertEqual(first["app"], "fusion")
        self.assertEqual(first["status"], 500)
        self.assertEqual(first["bytes"], 120)
        self.assertEqual(first["path"], "/api/examination/submit/?page=1&token=***")
        self.assertEqual(first["path_pattern"], "/api/examination/submit/")
        self.assertEqual(first["request_id"], "req-abc-1")
        self.assertEqual(first["ts"], datetime.datetime(2026, 12, 16, 5, 0, tzinfo=datetime.timezone.utc))
        self.assertEqual(len(first["line_key"]), 40)
        self.assertTrue(probe["probe"])
        self.assertIsNone(probe["upstream_time_ms"])
        self.assertFalse(first["probe"])
        self.assertEqual(sysadmin["app"], "sysadmin")

    def test_multiple_upstreams_and_garbage(self):
        line = nginx_lines()[0].replace('"upstream_time": "1.200"', '"upstream_time": "0.5, 0.7"')
        self.assertEqual(parse_nginx_line(line)["upstream_time_ms"], 500)
        self.assertIsNone(parse_nginx_line("not json"))
        self.assertIsNone(parse_nginx_line('{"time": "bad"}'))
        self.assertIsNone(parse_nginx_line("[1, 2]"))


class FingerprintTests(SimpleTestCase):
    def test_fingerprint_groups_same_culprit(self):
        a = fingerprint("fusion", "KeyError", traceback_text(lineno=812), "django.request", "x")
        b = fingerprint("fusion", "KeyError", traceback_text(lineno=900, exc="KeyError: 'other'"),
                        "django.request", "y")
        self.assertEqual(a[0], b[0])
        self.assertEqual(a[1], "applications/examination/api/views.py:submit_grades")
        self.assertEqual(a[2], "KeyError: 'NS1001'")
        c = fingerprint("fusion", "ValueError", traceback_text(exc="ValueError: x"), "django.request", "x")
        self.assertNotEqual(a[0], c[0])
        d = fingerprint("sysadmin", "KeyError", traceback_text(), "django.request", "x")
        self.assertNotEqual(a[0], d[0])

    def test_fingerprint_without_traceback(self):
        a = fingerprint("fusion", "", "", "django.request", "Internal Server Error: /api/x/12/")
        b = fingerprint("fusion", "", "", "django.request", "Internal Server Error: /api/x/13/")
        self.assertEqual(a[0], b[0])
        self.assertEqual(a[1], "django.request")
        self.assertEqual(a[2], "Internal Server Error: /api/x/12/")
        c = fingerprint("fusion", "", "", "django.request", "Internal Server Error: /api/y/12/")
        self.assertNotEqual(a[0], c[0])

    def test_sysadmin_culprit_path(self):
        tb = traceback_text(path="/home/fusion/Fusion_System_Administrator/Backend/backend/api/views/backups.py",
                            func="restore_backup")
        self.assertEqual(fingerprint("sysadmin", "KeyError", tb, "x", "y")[1], "api/views/backups.py:restore_backup")


class OversizedJournalFieldTests(SimpleTestCase):
    def test_null_message_is_kept_as_a_warning(self):
        # journalctl writes null for a field it would not print in full; keep a trace of it.
        entry = {"__CURSOR": "n1", "__REALTIME_TIMESTAMP": "1797393600000000",
                 "_SYSTEMD_UNIT": "fusion-client-backend.service", "PRIORITY": "6", "MESSAGE": None}
        row = parse_journal_entry(entry, unit_apps())
        self.assertIsNotNone(row)
        self.assertEqual(row["level"], "warning")
        self.assertEqual(row["message"], "message too large to read")
