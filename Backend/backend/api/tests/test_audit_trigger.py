"""The data-change audit trigger on ERP tables (Postgres only).

All data is synthetic. Each test installs the real ops/audit.sql and attaches
the trigger to the test database's tables, so the schema under test is the one
prod gets.
"""
import hashlib
import json
import time
from unittest import mock

from django.db import connection
from django.db.utils import ProgrammingError
from django.test import TestCase, tag

from iam.tests.erp_fixture import ErpFactory

from ..models.erp import AuthUser
from ..services import audit as audit_service
from ..services.audit import attach_all, install, uncovered

PROBE_DDL = """
CREATE TABLE audit_probe (
    id serial PRIMARY KEY,
    name text,
    aadhar_number text,
    photo bytea,
    note text
);
CREATE TABLE audit_probe_student (id_id integer PRIMARY KEY, sem integer);
CREATE TABLE audit_probe_pair (a integer, b integer, v text, PRIMARY KEY (a, b));
CREATE TABLE audit_probe_bank (
    id serial PRIMARY KEY, account_no text, bank_account text, pan_no text, iban_no text,
    otp_hash text, reset_token_hash text, token text, file_token text
)
"""


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@tag("postgres")
class AuditTriggerTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        with connection.cursor() as c:
            c.execute(PROBE_DDL)
        install()
        self.attached = attach_all()
        self.factory = ErpFactory(seed=31)
        self.mark = self._max_id()

    def _max_id(self):
        with connection.cursor() as c:
            c.execute("SELECT coalesce(max(id), 0) FROM fusion_audit_staging")
            return c.fetchone()[0]

    def staging(self):
        """Staging rows written since the test's setUp, oldest first."""
        with connection.cursor() as c:
            c.execute(
                "SELECT tbl, op, pk, changes, actor, role, role_verified, request_id, app, db_user, txid "
                "FROM fusion_audit_staging WHERE id > %s ORDER BY id", [self.mark])
            cols = [d[0] for d in c.description]
            rows = [dict(zip(cols, r)) for r in c.fetchall()]
        for row in rows:  # Django turns off psycopg2's jsonb decoding
            if isinstance(row["changes"], str):
                row["changes"] = json.loads(row["changes"])
        return rows

    def sql(self, statement, params=None):
        with connection.cursor() as c:
            c.execute(statement, params or [])

    def test_update_records_only_changed_columns(self):
        user = self.factory.account()
        self.mark = self._max_id()
        AuthUser.objects.filter(pk=user.pk).update(first_name="Asha")
        [row] = self.staging()
        self.assertEqual((row["tbl"], row["op"], row["pk"]), ("auth_user", "U", str(user.pk)))
        self.assertEqual(row["changes"], {"first_name": [user.first_name, "Asha"]})

    def test_noop_update_not_recorded(self):
        user = self.factory.account()
        self.mark = self._max_id()
        AuthUser.objects.filter(pk=user.pk).update(first_name=user.first_name)
        self.assertEqual(self.staging(), [])

    def test_last_login_only_update_not_recorded(self):
        user = self.factory.account()
        self.mark = self._max_id()
        self.sql("UPDATE auth_user SET last_login = now() WHERE id = %s", [user.pk])
        self.assertEqual(self.staging(), [])

    def test_insert_and_delete_record_whole_row(self):
        self.sql("INSERT INTO audit_probe (name) VALUES ('first')")
        self.sql("DELETE FROM audit_probe WHERE name = 'first'")
        inserted, deleted = self.staging()
        self.assertEqual(inserted["op"], "I")
        self.assertEqual(inserted["changes"]["name"], [None, "first"])
        self.assertNotIn("note", inserted["changes"])  # null on both sides: nothing to record
        self.assertEqual(deleted["op"], "D")
        self.assertEqual(deleted["changes"]["name"], ["first", None])
        self.assertEqual(inserted["pk"], deleted["pk"])

    def test_password_masked(self):
        user = self.factory.account()
        self.mark = self._max_id()
        AuthUser.objects.filter(pk=user.pk).update(password="pbkdf2_sha256$new")
        [row] = self.staging()
        self.assertEqual(row["changes"], {"password": ["***", "***"]})

    def test_aadhar_last4_and_fingerprint(self):
        self.sql("INSERT INTO audit_probe (aadhar_number) VALUES ('123456789012')")
        [row] = self.staging()
        self.assertEqual(row["changes"]["aadhar_number"],
                         [None, {"last4": "9012", "sha256": sha("123456789012")}])

    def test_bytea_column_recorded_as_changed(self):
        self.sql("INSERT INTO audit_probe (photo) VALUES ('abc'::bytea)")
        [row] = self.staging()
        self.assertEqual(row["changes"]["photo"],
                         [None, {"changed": True, "bytes": 3, "sha256": sha("abc")}])

    def test_huge_value_truncated(self):
        text = "x" * 5000
        self.sql("INSERT INTO audit_probe (note) VALUES (%s)", [text])
        [row] = self.staging()
        self.assertEqual(row["changes"]["note"],
                         [None, {"truncated": True, "bytes": 5000, "sha256": sha(text)}])

    def test_excluded_tables_have_no_trigger(self):
        self.sql("CREATE TABLE notifications_probe (id serial PRIMARY KEY)")
        newly = attach_all()
        self.assertEqual(newly, [])
        self.assertNotIn("django_session", self.attached)
        self.assertNotIn("fusion_audit_staging", self.attached)
        self.assertIn("audit_probe", self.attached)
        self.assertIn("auth_user", self.attached)
        self.assertEqual(uncovered(), [])

    def test_feedback_tables_are_not_audited(self):
        # Course feedback is anonymous: no audit row may tie an answer, or a
        # saved draft, to the student who wrote it.
        self.sql("CREATE TABLE academic_procedures_feedbackresponse (id serial PRIMARY KEY, note text)")
        self.sql("CREATE TABLE academic_procedures_feedbackdraft (id serial PRIMARY KEY, note text)")
        # A trigger attached before the table was excluded is taken off.
        self.sql("CREATE TRIGGER fusion_audit_trg AFTER INSERT OR UPDATE OR DELETE "
                 "ON academic_procedures_feedbackresponse "
                 "FOR EACH ROW EXECUTE PROCEDURE fusion_audit_fn('id')")
        self.sql("CREATE TRIGGER fusion_audit_truncate_trg AFTER TRUNCATE "
                 "ON academic_procedures_feedbackresponse "
                 "FOR EACH STATEMENT EXECUTE PROCEDURE fusion_audit_truncate_fn()")
        install()
        attach_all()
        self.sql("INSERT INTO academic_procedures_feedbackresponse (note) VALUES ('Good')")
        self.sql("INSERT INTO academic_procedures_feedbackdraft (note) VALUES ('Good')")
        self.sql("TRUNCATE academic_procedures_feedbackresponse")
        self.assertEqual(self.staging(), [])
        self.assertEqual(uncovered(), [])

    def test_context_settings_recorded(self):
        user = self.factory.account()
        self.mark = self._max_id()
        for key, value in (("fusion.actor", "skjain"), ("fusion.role", "HOD (CSE)"),
                           ("fusion.role_verified", "true"), ("fusion.request_id", "r1")):
            self.sql("SELECT set_config(%s, %s, false)", [key, value])
        try:
            AuthUser.objects.filter(pk=user.pk).update(first_name="Ravi")
        finally:
            for key in ("fusion.actor", "fusion.role", "fusion.role_verified", "fusion.request_id"):
                self.sql("SELECT set_config(%s, '', false)", [key])
        [row] = self.staging()
        self.assertEqual((row["actor"], row["role"], row["role_verified"], row["request_id"]),
                         ("skjain", "HOD (CSE)", True, "r1"))
        with connection.cursor() as c:
            c.execute("SELECT current_setting('application_name'), session_user")
            app, db_user = c.fetchone()
        self.assertEqual((row["app"], row["db_user"]), (app, db_user))
        self.assertIsNotNone(row["txid"])

    def test_write_succeeds_when_staging_missing(self):
        user = self.factory.account()
        self.sql("DROP TABLE fusion_audit_staging")
        AuthUser.objects.filter(pk=user.pk).update(first_name="Still saved")
        self.assertEqual(AuthUser.objects.get(pk=user.pk).first_name, "Still saved")

    def test_truncate_recorded(self):
        self.sql("INSERT INTO audit_probe (name) VALUES ('a')")
        self.mark = self._max_id()
        self.sql("TRUNCATE audit_probe")
        [row] = self.staging()
        self.assertEqual((row["tbl"], row["op"], row["pk"], row["changes"]), ("audit_probe", "T", None, {}))

    def test_bulk_update_one_row_each(self):
        self.sql("INSERT INTO audit_probe (name) SELECT 'n' || g FROM generate_series(1, 300) g")
        self.mark = self._max_id()
        started = time.monotonic()
        self.sql("UPDATE audit_probe SET name = name || '!'")
        elapsed = time.monotonic() - started
        self.assertEqual(len(self.staging()), 300)
        self.assertLess(elapsed, 2.0)

    def test_install_and_attach_idempotent(self):
        self.sql("INSERT INTO audit_probe (name) VALUES ('kept')")
        install()
        self.assertEqual(attach_all(), [])
        self.assertEqual(len(self.staging()), 1)

    def test_record_id_from_any_primary_key(self):
        self.sql("INSERT INTO audit_probe_student (id_id, sem) VALUES (7, 3)")
        self.sql("UPDATE audit_probe_student SET sem = 4 WHERE id_id = 7")
        self.sql("INSERT INTO audit_probe_pair (a, b, v) VALUES (1, 2, 'x')")
        self.sql("DELETE FROM audit_probe_pair")
        rows = self.staging()
        self.assertEqual([(r["tbl"], r["op"], r["pk"]) for r in rows], [
            ("audit_probe_student", "I", "7"), ("audit_probe_student", "U", "7"),
            ("audit_probe_pair", "I", "1,2"), ("audit_probe_pair", "D", "1,2")])

    def test_old_trigger_without_key_is_replaced(self):
        self.sql("DROP TRIGGER fusion_audit_trg ON audit_probe_student")
        self.sql("CREATE TRIGGER fusion_audit_trg AFTER INSERT OR UPDATE OR DELETE ON audit_probe_student "
                 "FOR EACH ROW EXECUTE PROCEDURE fusion_audit_fn()")
        self.assertIn("audit_probe_student", attach_all())
        self.sql("INSERT INTO audit_probe_student (id_id, sem) VALUES (9, 1)")
        self.assertEqual(self.staging()[-1]["pk"], "9")
        self.assertNotIn("audit_probe_student", attach_all())

    def test_bank_pan_otp_and_token_columns_masked(self):
        self.sql("INSERT INTO audit_probe_bank (account_no, bank_account, pan_no, iban_no, otp_hash, "
                 "reset_token_hash, token, file_token) VALUES ('123456789012', '99887766', 'ABCDE1234F', "
                 "'GB29NWBK60161331926819', 'h1', 'h2', 'tok', 'ftok')")
        changes = self.staging()[-1]["changes"]
        self.assertEqual(changes["account_no"][1], {"last4": "9012", "sha256": sha("123456789012")})
        self.assertEqual(changes["bank_account"][1]["last4"], "7766")
        self.assertEqual(changes["pan_no"][1]["last4"], "234F")
        self.assertEqual(changes["iban_no"][1]["last4"], "6819")
        for col in ("otp_hash", "reset_token_hash", "token", "file_token"):
            self.assertEqual(changes[col][1], "***", col)

    def test_one_table_without_rights_does_not_stop_the_rest(self):
        self.sql("DROP TRIGGER fusion_audit_trg ON audit_probe_pair")
        self.sql("DROP TRIGGER fusion_audit_trg ON audit_probe_student")
        real = audit_service._attach

        def attach(cursor, table, keys):
            if table == "audit_probe_pair":
                raise ProgrammingError("must be owner of table audit_probe_pair")
            return real(cursor, table, keys)

        with mock.patch.object(audit_service, "_attach", side_effect=attach):
            newly = attach_all()
        self.assertIn("audit_probe_student", newly)
        self.assertIn("audit_probe_pair", uncovered())
