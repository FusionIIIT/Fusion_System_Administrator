"""Role history survives a database restore (Postgres only). A restore is
simulated the way pg_restore --clean behaves: tables are rebuilt or replaced
without any row triggers firing. All data is synthetic."""
import uuid
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, tag

from iam.tests.erp_fixture import ErpFactory

from ..models import RoleHistoryRestoreBuffer
from ..models.erp import GlobalsHoldsdesignation, RoleHistory
from ..services import role_history as svc


def sql(statement, params=None):
    with connection.cursor() as c:
        c.execute(statement, params or [])


@tag("postgres")
class RoleHistoryRestoreTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        sql("DROP TABLE IF EXISTS sysadmin_role_history")
        svc.install()
        self.factory = ErpFactory(seed=51)
        self.a = self.factory.employee(kind="faculty", department="CSE")
        self.b = self.factory.employee(kind="faculty", department="CSE")
        self.factory.designation("HOD")

    def events(self, user):
        return [(r.action, r.app, r.actor) for r in
                RoleHistory.objects.filter(user_id=user.id).order_by("changed_at", "id")]

    def restore_older_state(self):
        """Roles go back to an older state with no trigger firing: A loses HOD, B has it."""
        sql("SET CONSTRAINTS ALL IMMEDIATE")            # flush deferred FK checks so ALTER is allowed
        sql("ALTER TABLE globals_holdsdesignation DISABLE TRIGGER sysadmin_role_history_trg")
        GlobalsHoldsdesignation.objects.filter(user_id=self.a.id).delete()
        self.factory.holds(self.b, "HOD")
        sql("ALTER TABLE globals_holdsdesignation ENABLE TRIGGER sysadmin_role_history_trg")

    def test_restore_merges_history_and_reconciles(self):
        self.factory.holds(self.a, "HOD")
        rid = uuid.uuid4()
        self.assertEqual(svc.before_restore(rid), 1)
        self.restore_older_state()
        sql("TRUNCATE sysadmin_role_history")              # the dump's (older, empty) history

        result = svc.after_restore(rid, "op", "backup 2026-12-01 12:00")

        self.assertEqual(self.events(self.a), [("assigned", "fusion_sysadmin", None),
                                               ("removed", "database restore", "op")])
        self.assertEqual(self.events(self.b), [("assigned", "database restore", "op")])
        self.assertEqual((result["merged"], result["reconciled_removed"], result["reconciled_assigned"]),
                         (1, 1, 1))
        self.assertEqual(RoleHistory.objects.filter(app="database restore").first().note,
                         "restore backup 2026-12-01 12:00")
        self.assertFalse(RoleHistoryRestoreBuffer.objects.filter(restore_id=rid).exists())

    def test_merge_does_not_duplicate_rows_the_dump_kept(self):
        self.factory.holds(self.a, "HOD")
        rid = uuid.uuid4()
        svc.before_restore(rid)
        result = svc.after_restore(rid, "op", "same state")    # nothing changed
        self.assertEqual(result, {"merged": 0, "reconciled_removed": 0, "reconciled_assigned": 0})
        self.assertEqual(len(self.events(self.a)), 1)

    def test_restore_from_pre_install_backup_keeps_history_and_trigger(self):
        self.factory.holds(self.a, "HOD")
        rid = uuid.uuid4()
        svc.before_restore(rid)
        sql("DROP TRIGGER sysadmin_role_history_trg ON globals_holdsdesignation")
        sql("DROP TABLE sysadmin_role_history")
        self.assertFalse(svc.tracking_active())

        svc.after_restore(rid, "op", "old backup")

        self.assertTrue(svc.tracking_active())
        self.assertEqual([e[0] for e in self.events(self.a)], ["assigned"])
        self.assertEqual(RoleHistory.objects.filter(note="initial load").count(), 0)
        self.factory.holds(self.b, "HOD")
        self.assertEqual([e[0] for e in self.events(self.b)], ["assigned"])

    def test_before_restore_without_history_table_is_zero(self):
        sql("DROP TABLE sysadmin_role_history")
        self.assertEqual(svc.before_restore(uuid.uuid4()), 0)

    def test_repair_command_reinstalls_and_reconciles(self):
        self.factory.holds(self.a, "HOD")
        sql("DROP TRIGGER sysadmin_role_history_trg ON globals_holdsdesignation")
        self.factory.holds(self.b, "HOD")                  # made while tracking was off
        out = StringIO()
        call_command("role_history_repair", stdout=out)
        self.assertTrue(svc.tracking_active())
        self.assertEqual(self.events(self.b), [("assigned", "role history repair", "command: role_history_repair")])
        self.assertEqual(RoleHistory.objects.get(user_id=self.b.id).note, "repair")
        self.assertIn("1 assigned", out.getvalue())

    def test_saved_history_left_by_a_failed_restore_is_merged_by_the_next(self):
        self.factory.holds(self.a, "HOD")
        svc.before_restore(uuid.uuid4())            # its after_restore never ran
        sql("TRUNCATE sysadmin_role_history")        # history lost by the failed restore
        rid = uuid.uuid4()
        svc.before_restore(rid)                      # copies the (now empty) history
        svc.after_restore(rid, "op", "retry")
        self.assertEqual([e[0] for e in self.events(self.a)], ["assigned"])
        self.assertEqual(RoleHistory.objects.filter(note="initial load").count(), 0)
        self.assertFalse(RoleHistoryRestoreBuffer.objects.exists())

    def test_repair_merges_saved_history_without_a_fresh_initial_load(self):
        self.factory.holds(self.a, "HOD")
        svc.before_restore(uuid.uuid4())
        sql("TRUNCATE sysadmin_role_history")
        call_command("role_history_repair", stdout=StringIO())
        self.assertEqual([e[0] for e in self.events(self.a)], ["assigned"])
        self.assertEqual(RoleHistory.objects.filter(note="initial load").count(), 0)
        self.assertFalse(RoleHistoryRestoreBuffer.objects.exists())

    def test_tracking_is_reinstalled_even_if_saved_history_is_unreachable(self):
        sql("DROP TRIGGER sysadmin_role_history_trg ON globals_holdsdesignation")
        with patch.object(RoleHistoryRestoreBuffer.objects, "exists", side_effect=RuntimeError("system_db down")), \
                patch.object(RoleHistoryRestoreBuffer.objects, "order_by", side_effect=RuntimeError("system_db down")):
            with self.assertRaises(RuntimeError):
                svc.after_restore(uuid.uuid4(), "op", "b")
        self.assertTrue(svc.tracking_active())

    def test_reconcile_locks_role_table_against_writes(self):
        """A live role change between reconcile's two reads would be logged twice."""
        seen = []
        real = svc.open_periods

        def spy():
            with connection.cursor() as c:
                c.execute("SELECT mode FROM pg_locks WHERE pid = pg_backend_pid() "
                          "AND relation = 'globals_holdsdesignation'::regclass")
                seen.extend(row[0] for row in c.fetchall())
            return real()

        with patch.object(svc, "open_periods", side_effect=spy):
            svc.reconcile(actor="op", note="t")
        self.assertIn("ShareLock", seen)
