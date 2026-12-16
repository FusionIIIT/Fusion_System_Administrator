"""Action lines go to UserAction; audit staging rows are copied hash-chained.

All data is synthetic.
"""
import hashlib
import json

from django.db import connection
from django.test import TestCase, tag
from django.utils import timezone

from ..logs.audit_source import AuditStagingSource, canonical, store_audit_rows, verify_chain
from ..logs.ingest import ingest_events
from ..logs.parse import parse_journal_entry
from ..models import AuditChange, LogEvent, UserAction
from ..services.audit import install
from .logs_helpers import json_entry, unit_apps

T0 = 1_766_000_000_000_000  # microseconds


def rows(*entries):
    return [parse_journal_entry(e, unit_apps()) for e in entries]


class ActionRoutingTests(TestCase):
    databases = {"default", "system_db"}

    def test_action_line_goes_to_user_action_only(self):
        ingest_events(rows(json_entry(
            "c1", T0, level="info", logger="applications.audit", message="write", action="write",
            method="POST", path="/examination/api/upload_grades_prof/?course=CS3011", status=200,
            username="fac1", role="HOD (CSE)", role_verified=True, ip="10.0.0.5", request_id="r1")))
        self.assertEqual(LogEvent.objects.using("system_db").count(), 0)
        action = UserAction.objects.using("system_db").get()
        self.assertEqual((action.kind, action.user, action.role, action.role_verified, action.status,
                          action.method, action.path_pattern, action.request_id, action.app),
                         ("write", "fac1", "HOD (CSE)", True, 200, "POST",
                          "/examination/api/upload_grades_prof/", "r1", "fusion"))

    def test_login_failed_goes_to_both(self):
        ingest_events(rows(json_entry(
            "c2", T0, level="warning", logger="applications.globals.auth", message="login failed",
            action="login_failed", username="23bcs999", ip="1.2.3.4")))
        self.assertEqual(UserAction.objects.using("system_db").get().kind, "login_failed")
        self.assertEqual(LogEvent.objects.using("system_db").get().level, "warning")

    def test_console_login_kept_for_admin_activity(self):
        ingest_events(rows(json_entry(
            "c3", T0, unit="fusion-sysadmin.service", app="sysadmin", level="info", logger="backend.auth",
            message="console login ok", action="login", username="systemadmin")))
        self.assertEqual(UserAction.objects.using("system_db").get().kind, "login")
        self.assertEqual(LogEvent.objects.using("system_db").count(), 1)

    def test_fusion_login_ok_is_not_a_log_line(self):
        ingest_events(rows(json_entry(
            "c4", T0, level="info", logger="applications.globals.auth", message="login ok",
            action="login", username="fac1")))
        self.assertEqual(UserAction.objects.using("system_db").count(), 1)
        self.assertEqual(LogEvent.objects.using("system_db").count(), 0)

    def test_info_from_other_loggers_still_dropped(self):
        self.assertEqual(rows(json_entry("c5", T0, level="info", logger="applications.other")), [None])

    def test_same_cursor_stored_once(self):
        entry = json_entry("c6", T0, level="info", logger="applications.audit", message="write",
                           action="write", username="fac1")
        ingest_events(rows(entry))
        ingest_events(rows(entry))
        self.assertEqual(UserAction.objects.using("system_db").count(), 1)


STAGE = """INSERT INTO fusion_audit_staging (at, tbl, op, pk, changes, actor, app, db_user, txid)
           VALUES (clock_timestamp(), %s, 'U', %s, %s::jsonb, %s, 'fusion_web', session_user, txid_current())"""


@tag("postgres")
class AuditCopyTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        install()
        self.source = AuditStagingSource()

    def stage(self, n, start=1):
        with connection.cursor() as c:
            for i in range(start, start + n):
                c.execute(STAGE, ["examination_student_grades", str(i), json.dumps({"grade": ["B", "A"]}), "fac1"])

    def staging_count(self):
        with connection.cursor() as c:
            c.execute("SELECT count(*) FROM fusion_audit_staging")
            return c.fetchone()[0]

    def copy(self, delete=True):
        items, _ = self.source.read({})
        return store_audit_rows(items, delete=delete)

    def chain(self):
        return list(AuditChange.objects.using("system_db").order_by("id"))

    def test_copy_moves_rows_and_chains(self):
        self.stage(3)
        self.assertEqual(self.copy(), 3)
        self.assertEqual(self.staging_count(), 0)
        prev = ""
        for row in self.chain():
            self.assertEqual(row.prev_hash, prev)
            self.assertEqual(row.hash, hashlib.sha256((prev + canonical(row)).encode()).hexdigest())
            prev = row.hash
        first = self.chain()[0]
        self.assertEqual((first.tbl, first.op, first.record_pk, first.changes, first.actor, first.app),
                         ("examination_student_grades", "U", "1", {"grade": ["B", "A"]}, "fac1", "fusion_web"))

    def test_overlong_values_from_psql_are_clipped_not_stuck(self):
        with connection.cursor() as c:
            c.execute("INSERT INTO fusion_audit_staging (at, tbl, op, pk, changes, actor, role, request_id, app, "
                      "db_user, txid) VALUES (clock_timestamp(), 't', 'U', %s, '{}', %s, %s, %s, 'psql', 'x', 1)",
                      ["p" * 300, "a" * 300, "r" * 300, "q" * 300])
        self.assertEqual(self.copy(), 1)
        row = self.chain()[0]
        self.assertEqual((len(row.record_pk), len(row.role), len(row.request_id)), (64, 100, 64))
        self.assertIsNone(verify_chain())

    def test_overlong_action_line_values_are_clipped(self):
        ingest_events([{"source_cursor": "long1", "ts": timezone.now(), "app": "fusion", "level": "info",
                        "logger": "applications.audit", "message": "write", "action": "write",
                        "user": "u" * 400, "role": "r" * 400, "request_id": "q" * 400, "path": "/x/"}])
        row = UserAction.objects.using("system_db").get(source_cursor="long1")
        self.assertEqual((len(row.user), len(row.role), len(row.request_id)), (150, 100, 64))

    def test_copy_twice_stores_once(self):
        self.stage(3)
        self.copy(delete=False)  # a crash after storing, before the staging rows were deleted
        self.copy()
        self.assertEqual(len(self.chain()), 3)
        self.assertEqual(self.staging_count(), 0)
        self.assertIsNone(verify_chain())

    def test_ids_restart_after_restore(self):
        self.stage(3)
        self.copy()
        with connection.cursor() as c:
            c.execute("ALTER SEQUENCE fusion_audit_staging_id_seq RESTART WITH 1")
        self.stage(2, start=10)
        self.copy()
        self.assertEqual(len(self.chain()), 5)
        self.assertEqual([r.record_pk for r in self.chain()][-2:], ["10", "11"])

    def test_verify_chain_detects_edit_and_delete(self):
        self.stage(3)
        self.copy()
        first, second, third = self.chain()
        self.assertIsNone(verify_chain())
        AuditChange.objects.using("system_db").filter(pk=second.pk).update(changes={"grade": ["B", "A+"]})
        self.assertEqual(verify_chain(), second.pk)
        AuditChange.objects.using("system_db").filter(pk=second.pk).delete()
        self.assertEqual(verify_chain(), third.pk)
