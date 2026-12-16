"""The role-history trigger on globals_holdsdesignation (Postgres only).

All data is synthetic. Each test starts from the real install script, not the
table Django's test setup builds for the unmanaged model, so the schema under
test is the one prod gets.
"""
from django.db import ProgrammingError, connection, transaction
from django.test import TestCase, tag
from django.utils import timezone

from iam.tests.erp_fixture import ErpFactory

from ..models.erp import AuthUser, GlobalsDesignation, GlobalsHoldsdesignation, RoleHistory
from ..services.role_history import install


def fresh_install():
    with connection.cursor() as c:
        c.execute("DROP TABLE IF EXISTS sysadmin_role_history")
    install()


@tag("postgres")
class RoleHistoryTriggerTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        self.factory = ErpFactory(seed=21)
        self.user = self.factory.employee(kind="faculty", department="CSE")

    def rows(self, **filters):
        return list(RoleHistory.objects.filter(**filters).order_by("id"))

    def test_initial_load_one_row_per_holder(self):
        other = self.factory.employee(kind="staff", department="CSE")
        self.factory.holds(self.user, "HOD")
        self.factory.holds(other, "Registrar")
        fresh_install()
        loaded = self.rows(note="initial load")
        self.assertEqual(sorted(r.username for r in loaded), sorted([self.user.username, other.username]))
        for row in loaded:
            held = GlobalsHoldsdesignation.objects.get(user_id=row.user_id).held_at
            self.assertEqual(row.changed_at, held)
            self.assertEqual(row.action, "assigned")
            self.assertLess(abs((timezone.now() - row.recorded_at).total_seconds()), 60)

    def test_initial_load_role_without_held_at(self):
        # On prod some roles were given by SQL with no held_at (the column is
        # nullable there). The install must still load them, dated "on or
        # before" the install, instead of failing on changed_at NOT NULL.
        with connection.cursor() as c:
            c.execute("ALTER TABLE globals_holdsdesignation ALTER COLUMN held_at DROP NOT NULL")
        holds = self.factory.holds(self.user, "Dean Academic")
        with connection.cursor() as c:
            c.execute("UPDATE globals_holdsdesignation SET held_at = NULL WHERE id = %s", [holds.pk])
        fresh_install()
        [row] = self.rows(note="initial load")
        self.assertEqual((row.username, row.designation, row.action),
                         (self.user.username, "Dean Academic", "assigned"))
        self.assertEqual(row.changed_at, row.recorded_at)

    def test_insert_logs_assigned(self):
        fresh_install()
        self.factory.holds(self.user, "HOD")
        [row] = self.rows()
        self.assertEqual((row.action, row.username, row.designation, row.working_username),
                         ("assigned", self.user.username, "HOD", self.user.username))
        self.assertIsNone(row.actor)
        with connection.cursor() as c:
            c.execute("SELECT current_setting('application_name'), session_user")
            app, db_user = c.fetchone()
        self.assertEqual((row.app, row.db_user), (app, db_user))

    def test_delete_logs_removed(self):
        fresh_install()
        holds = self.factory.holds(self.user, "HOD")
        holds.delete()
        self.assertEqual([r.action for r in self.rows()], ["assigned", "removed"])
        self.assertEqual(self.rows()[1].designation, "HOD")

    def test_designation_change_logs_removed_then_assigned(self):
        fresh_install()
        holds = self.factory.holds(self.user, "HOD")
        dean = self.factory.designation("Dean")
        GlobalsHoldsdesignation.objects.filter(pk=holds.pk).update(designation=dean)
        self.assertEqual([(r.action, r.designation) for r in self.rows()],
                         [("assigned", "HOD"), ("removed", "HOD"), ("assigned", "Dean")])

    def test_held_at_only_update_logs_nothing(self):
        fresh_install()
        holds = self.factory.holds(self.user, "HOD")
        GlobalsHoldsdesignation.objects.filter(pk=holds.pk).update(held_at=timezone.now())
        holds.save()
        self.assertEqual(len(self.rows()), 1)

    def test_user_delete_logs_removal_with_username(self):
        fresh_install()
        self.factory.holds(self.user, "HOD")
        username = self.user.username
        GlobalsHoldsdesignation.objects.filter(user_id=self.user.id).delete()
        AuthUser.objects.filter(pk=self.user.pk).delete()
        removed = self.rows(action="removed")
        self.assertEqual([(r.username, r.designation) for r in removed], [(username, "HOD")])

    def test_missing_user_or_designation_still_logs(self):
        fresh_install()
        holds = self.factory.holds(self.user, "HOD")
        with connection.cursor() as c:
            # A row whose user and designation no longer resolve (FKs off for the test).
            c.execute("SET session_replication_role = replica")
            c.execute("UPDATE globals_holdsdesignation SET user_id = 999999, designation_id = 999999 "
                      "WHERE id = %s", [holds.pk])
            c.execute("SET session_replication_role = origin")
            c.execute("DELETE FROM globals_holdsdesignation WHERE id = %s", [holds.pk])
        last = self.rows()[-1]
        self.assertEqual((last.action, last.user_id, last.username, last.designation),
                         ("removed", 999999, None, None))

    def test_install_is_idempotent(self):
        self.factory.holds(self.user, "HOD")
        fresh_install()
        install()
        install()
        self.assertEqual(len(self.rows(note="initial load")), 1)
        other = self.factory.employee(kind="staff", department="CSE")
        self.factory.holds(other, "Registrar")
        self.assertEqual(len(self.rows(username=other.username)), 1)

    def test_actor_setting_is_recorded(self):
        fresh_install()
        with transaction.atomic():
            with connection.cursor() as c:
                c.execute("SELECT set_config('fusion.actor', 'op1', true)")
            self.factory.holds(self.user, "HOD")
        self.assertEqual(self.rows()[0].actor, "op1")

    def test_designation_is_looked_up_by_name(self):
        fresh_install()
        self.factory.holds(self.user, "HOD")
        hod = GlobalsDesignation.objects.get(name="HOD")
        self.assertEqual(self.rows()[0].designation_id, hod.id)

    def test_user_without_history_rights_can_still_change_roles(self):
        """The trigger writes with its owner's rights, so a role change by any
        database user is logged, never refused, and db_user is the login user."""
        fresh_install()
        hod = self.factory.designation("HOD")
        with connection.cursor() as c:
            c.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rh_limited') "
                      "THEN CREATE ROLE rh_limited; END IF; END $$")
            c.execute("GRANT INSERT, SELECT ON globals_holdsdesignation TO rh_limited")
            c.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO rh_limited")
            c.execute("SET ROLE rh_limited")
            try:
                c.execute("INSERT INTO globals_holdsdesignation (held_at, designation_id, user_id, working_id) "
                          "VALUES (now(), %s, %s, %s)", [hod.id, self.user.id, self.user.id])
            finally:
                c.execute("RESET ROLE")
            c.execute("SELECT session_user")
            login = c.fetchone()[0]
        [row] = self.rows()
        self.assertEqual((row.action, row.designation, row.db_user), ("assigned", "HOD", login))

    def test_logging_helper_cannot_be_called_directly(self):
        """Only the trigger may write history; a database user calling the helper
        itself (to forge a row) is refused."""
        fresh_install()
        with connection.cursor() as c:
            c.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rh_limited') "
                      "THEN CREATE ROLE rh_limited; END IF; END $$")
            c.execute("SAVEPOINT forge")
            c.execute("SET ROLE rh_limited")
            with self.assertRaisesRegex(Exception, "permission denied"):
                c.execute("SELECT sysadmin_role_history_log('assigned', 1, 1, 1)")
            c.execute("ROLLBACK TO SAVEPOINT forge")
            c.execute("RESET ROLE")
        self.assertEqual(self.rows(), [])

    def test_role_change_survives_a_failed_log(self):
        """If logging fails (history table gone), the role change still happens."""
        fresh_install()
        with connection.cursor() as c:
            c.execute("DROP TABLE sysadmin_role_history")
        holds = self.factory.holds(self.user, "HOD")
        self.assertTrue(GlobalsHoldsdesignation.objects.filter(pk=holds.pk).exists())

    def test_long_actor_is_truncated_not_refused(self):
        fresh_install()
        with transaction.atomic():
            with connection.cursor() as c:
                c.execute("SELECT set_config('fusion.actor', %s, true)", ["x" * 300])
            self.factory.holds(self.user, "HOD")
        self.assertEqual(self.rows()[0].actor, "x" * 150)

    def test_trigger_function_cannot_be_reused_to_forge_rows(self):
        fresh_install()
        with connection.cursor() as c:
            c.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rh_limited') "
                      "THEN CREATE ROLE rh_limited; END IF; END $$")
            c.execute("GRANT CREATE ON SCHEMA public TO rh_limited")
            c.execute("SAVEPOINT forge")
            c.execute("SET ROLE rh_limited")
            c.execute("CREATE TABLE rh_forge (user_id bigint, designation_id bigint, working_id bigint)")
            try:
                c.execute("CREATE TRIGGER rh_forge_trg AFTER INSERT ON rh_forge "
                          "FOR EACH ROW EXECUTE PROCEDURE sysadmin_role_history_fn()")
                c.execute("INSERT INTO rh_forge VALUES (1, 1, 1)")
                c.execute("RESET ROLE")
                c.execute("SELECT count(*) FROM sysadmin_role_history")   # before the rollback below
                forged = c.fetchone()[0]
            except ProgrammingError:                       # refused outright is also fine
                forged = 0
            c.execute("ROLLBACK TO SAVEPOINT forge")
            c.execute("RESET ROLE")
            c.execute("REVOKE CREATE ON SCHEMA public FROM rh_limited")
        self.assertEqual(forged, 0)

    def test_reinstall_keeps_the_existing_trigger(self):
        """Re-running the install must not drop and recreate the trigger: DROP TRIGGER
        locks the role table against reads until the install transaction ends."""
        fresh_install()
        with connection.cursor() as c:
            c.execute("SELECT oid FROM pg_trigger WHERE tgname = 'sysadmin_role_history_trg'")
            before = c.fetchone()[0]
            install()
            c.execute("SELECT oid FROM pg_trigger WHERE tgname = 'sysadmin_role_history_trg'")
            after = c.fetchone()[0]
        self.assertEqual(before, after)

    def test_install_re_enables_a_disabled_trigger(self):
        fresh_install()
        with connection.cursor() as c:
            c.execute("ALTER TABLE globals_holdsdesignation DISABLE TRIGGER sysadmin_role_history_trg")
        install()
        self.factory.holds(self.user, "HOD")
        self.assertEqual(len(self.rows()), 1)

    def test_changes_in_one_transaction_get_increasing_times(self):
        """changed_at is the time of each change, not the start of its transaction,
        so pairing by time follows the real order."""
        fresh_install()
        with transaction.atomic():
            holds = self.factory.holds(self.user, "HOD")
            with connection.cursor() as c:
                c.execute("SELECT pg_sleep(0.01)")
            holds.delete()
        assigned, removed = self.rows()
        self.assertLess(assigned.changed_at, removed.changed_at)

    def test_django_user_delete_cascade_logs_removal(self):
        fresh_install()
        self.factory.holds(self.user, "HOD")
        username = self.user.username
        AuthUser.objects.filter(pk=self.user.pk).delete()      # Django's own cascade
        removed = self.rows(action="removed")
        self.assertEqual([(r.username, r.designation) for r in removed], [(username, "HOD")])
