"""Faculty service status, kept in system_db, decides login: only In Service
and On Lien keep it. All data is synthetic."""
import datetime
from unittest import mock
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from django.urls import reverse
from rest_framework.test import APITestCase

from iam.tests.erp_fixture import ErpFactory

from ..models import ArchiveLog, FacultyStatusChange
from ..models.erp import AuthUser, GlobalsExtrainfo, GlobalsFaculty
from ..services import faculty_status as svc
from ..services.archive import ServiceError


def make_faculty(factory, department="CSE"):
    user = factory.employee(kind="faculty", department=department)
    GlobalsFaculty.objects.create(id=GlobalsExtrainfo.objects.get(user=user))
    return user


class FacultyStatusTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        factory = ErpFactory(seed=5)
        self.prof = make_faculty(factory)
        self.other = make_faculty(factory, department="ECE")
        factory.student(roll_no="21BCS001")

    def row(self, username):
        rows = svc.list_faculty()["results"]
        return next((r for r in rows if r["username"] == username), None)

    def set(self, status="ON_LIEN", other_text="", date="2026-07-01", remarks="", username=None):
        return svc.set_status(username or self.prof.username, status, other_text, date, remarks, "op")

    def assertRefused(self, code, fn, *args, **kwargs):
        with self.assertRaises(ServiceError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.status, code)
        return ctx.exception.payload["message"]

    def test_default_is_in_service(self):
        row = self.row(self.prof.username)
        self.assertEqual((row["status"], row["status_label"], row["effective_from"]),
                         ("IN_SERVICE", "In Service", None))

    def test_list_carries_options_in_order(self):
        options = svc.list_faculty()["options"]
        self.assertEqual(options[0], {"value": "IN_SERVICE", "label": "In Service"})
        self.assertEqual(options[1], {"value": "ON_LIEN", "label": "On Lien"})
        self.assertEqual(options[-1], {"value": "OTHER", "label": "Other"})
        self.assertEqual(len(options), 18)

    def test_set_and_list_current(self):
        self.set(remarks="Order 12/2026")
        row = self.row(self.prof.username)
        self.assertEqual((row["status"], row["status_label"], row["effective_from"], row["changed_by"]),
                         ("ON_LIEN", "On Lien", "2026-07-01", "op"))
        self.assertEqual(FacultyStatusChange.objects.count(), 1)
        self.assertEqual(self.row(self.other.username)["status"], "IN_SERVICE")

    def test_latest_date_wins(self):
        self.set("ON_LIEN", date="2026-07-01")
        self.set("IN_SERVICE", date="2026-01-01")
        self.assertEqual(self.row(self.prof.username)["status"], "ON_LIEN")
        history = svc.history(self.prof.username)["results"]
        self.assertEqual([h["status"] for h in history], ["IN_SERVICE", "ON_LIEN"])

    def test_other_requires_text(self):
        message = self.assertRefused(400, self.set, "OTHER", other_text="   ")
        self.assertIn("Specify", message)
        self.set("OTHER", other_text="Visiting abroad")
        row = self.row(self.prof.username)
        self.assertEqual((row["status"], row["status_label"], row["other_text"]),
                         ("OTHER", "Visiting abroad", "Visiting abroad"))

    def test_other_text_dropped_for_normal_status(self):
        self.set("ON_DEPUTATION", other_text="x")
        self.assertEqual(FacultyStatusChange.objects.get().other_text, "")

    def test_rejects_unknown_status_bad_date_long_text(self):
        self.assertRefused(400, self.set, "ON_HOLIDAY")
        self.assertRefused(400, self.set, date="16-12-2026")
        self.assertRefused(400, self.set, date="")
        self.assertRefused(400, self.set, date=None)
        self.assertRefused(400, self.set, "OTHER", other_text="x" * 101)
        self.assertRefused(400, self.set, remarks="x" * 256)
        self.assertEqual(FacultyStatusChange.objects.count(), 0)

    def test_rejects_non_faculty(self):
        self.assertRefused(404, self.set, username="21BCS001")
        self.assertRefused(404, self.set, username="nobody")
        self.assertRefused(404, svc.history, "21BCS001")
        self.assertEqual(FacultyStatusChange.objects.count(), 0)

    def test_history_requires_username(self):
        self.assertRefused(400, svc.history, "")

    def test_username_case_insensitive(self):
        self.set(username=self.prof.username.upper())
        self.assertEqual(FacultyStatusChange.objects.get().username, self.prof.username)
        history = svc.history(self.prof.username.upper())
        self.assertEqual(history["username"], self.prof.username)
        self.assertEqual(len(history["results"]), 1)

    def test_same_as_current_refused(self):
        self.set("ON_LIEN", date="2026-07-01")
        self.assertIn("already", self.assertRefused(400, self.set, "ON_LIEN", date="2026-07-01"))
        self.set("ON_LIEN", date="2026-08-01")
        self.assertEqual(FacultyStatusChange.objects.count(), 2)

    def test_success_message(self):
        result = self.set("ON_LIEN", date="2026-07-01")
        name = f"{self.prof.first_name} {self.prof.last_name}"
        self.assertEqual(result["message"], f"{name} marked On Lien from 01-07-2026.")
        self.assertEqual(result["row"]["status"], "ON_LIEN")


class FacultyStatusApiTests(APITestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        self.prof = make_faculty(ErpFactory(seed=6))

    def login(self, staff):
        operator = User.objects.create_user(username="operator", password="x", is_staff=staff)
        self.client.force_authenticate(user=operator)

    def post_set(self, **overrides):
        body = {"username": self.prof.username, "status": "ON_LIEN", "other_text": "",
                "effective_from": "2026-07-01", "remarks": "Order 12/2026"}
        body.update(overrides)
        return self.client.post(reverse("faculty-status-set"), body, format="json")

    def test_staff_can_set_and_read(self):
        self.login(staff=True)
        self.assertEqual(self.post_set().status_code, 200)
        rows = self.client.get(reverse("faculty-status-list")).json()["results"]
        self.assertEqual([(r["username"], r["status"]) for r in rows], [(self.prof.username, "ON_LIEN")])
        response = self.client.get(reverse("faculty-status-history"), {"username": self.prof.username})
        history = response.json()["results"]
        self.assertEqual((len(history), history[0]["changed_by"]), (1, "operator"))

    def test_non_staff_cannot_set(self):
        self.login(staff=False)
        self.assertEqual(self.post_set().status_code, 403)
        self.assertEqual(FacultyStatusChange.objects.count(), 0)
        self.assertEqual(self.client.get(reverse("faculty-status-list")).status_code, 200)

    def test_anonymous_cannot_read(self):
        self.assertIn(self.client.get(reverse("faculty-status-list")).status_code, (401, 403))

    def test_validation_error_is_400_json(self):
        self.login(staff=True)
        response = self.post_set(status="OTHER", other_text=" ")
        self.assertEqual(response.status_code, 400)
        self.assertIs(response.json()["success"], False)

    def test_history_requires_username(self):
        self.login(staff=True)
        self.assertEqual(self.client.get(reverse("faculty-status-history")).status_code, 400)

    def test_change_restore_cancel_endpoints(self):
        self.login(staff=True)
        today = svc.today_ist()
        response = self.client.post(reverse("faculty-status-change"), {
            "usernames": [self.prof.username], "status": "RETIRED", "other_text": "",
            "effective_from": svc.today_ist().isoformat(), "remarks": ""}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AuthUser.objects.get(pk=self.prof.pk).is_active)
        response = self.client.post(reverse("faculty-status-restore"), {"usernames": [self.prof.username]},
                                    format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(AuthUser.objects.get(pk=self.prof.pk).is_active)
        later = (today + datetime.timedelta(days=30)).isoformat()
        self.client.post(reverse("faculty-status-change"), {
            "usernames": [self.prof.username], "status": "RETIRED", "effective_from": later}, format="json")
        upcoming = FacultyStatusChange.objects.get(effective_from=later)
        response = self.client.post(reverse("faculty-status-cancel"), {"id": upcoming.id}, format="json")
        self.assertEqual(response.status_code, 200)
        upcoming.refresh_from_db()
        self.assertEqual(upcoming.cancelled_by, "operator")

    def test_non_staff_cannot_change_restore_or_cancel(self):
        self.login(staff=False)
        for name, body in (("faculty-status-change", {"usernames": [self.prof.username], "status": "RETIRED",
                                                      "effective_from": "2026-12-16"}),
                           ("faculty-status-restore", {"usernames": [self.prof.username]}),
                           ("faculty-status-cancel", {"id": 1})):
            self.assertEqual(self.client.post(reverse(name), body, format="json").status_code, 403, name)
        self.assertTrue(AuthUser.objects.get(pk=self.prof.pk).is_active)


TODAY = datetime.date(2026, 12, 16)


class StatusRuleTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        factory = ErpFactory(seed=7)
        self.prof = make_faculty(factory).username
        self.other = make_faculty(factory, department="ECE").username
        factory.student(roll_no="21BCS001")

    def change(self, status, date="2026-12-16", other_text="", usernames=None):
        return svc.change_status(usernames or [self.prof], status, other_text, date, "", "op", today=TODAY)

    def account(self, username):
        user = AuthUser.objects.get(username=username)
        return user.is_active, GlobalsExtrainfo.objects.get(user=user).user_status

    def test_on_lien_keeps_login(self):
        result = self.change("ON_LIEN")
        self.assertEqual(self.account(self.prof), (True, "PRESENT"))
        self.assertEqual(result["login"], "kept")
        self.assertFalse(ArchiveLog.objects.exists())

    def test_retired_cuts_login_and_logs(self):
        result = self.change("RETIRED")
        self.assertEqual(self.account(self.prof), (False, "ARCHIVED"))
        log = ArchiveLog.objects.get()
        self.assertEqual((log.user_type, log.action, log.previous_status, log.new_status, log.performed_by),
                         ("faculty", "archive", "PRESENT", "ARCHIVED", "op"))
        self.assertIsNotNone(FacultyStatusChange.objects.get().applied_at)
        self.assertEqual(result["login"], "cut")

    def test_other_cuts_login(self):
        self.change("OTHER", other_text="Transferred")
        self.assertEqual(self.account(self.prof), (False, "ARCHIVED"))

    def test_future_date_only_records(self):
        result = self.change("RETIRED", date="2026-12-31")
        self.assertEqual(self.account(self.prof), (True, "PRESENT"))
        self.assertTrue(result["scheduled"])
        self.assertIsNone(FacultyStatusChange.objects.get().applied_at)
        self.assertIn("31-12-2026", result["message"])

    def test_bulk_reports_non_faculty_and_changes_the_rest(self):
        result = self.change("RESIGNED", usernames=[self.prof.upper(), "21BCS001", "nobody", self.other])
        self.assertEqual(result["processed"], [self.prof, self.other])
        self.assertEqual(result["failed"], ["21BCS001", "nobody"])
        self.assertEqual(self.account(self.prof), (False, "ARCHIVED"))
        self.assertEqual(self.account(self.other), (False, "ARCHIVED"))
        self.assertEqual(self.account("21BCS001"), (True, "PRESENT"))

    def test_empty_selection_refused(self):
        with self.assertRaises(ServiceError) as ctx:
            svc.change_status([], "RETIRED", "", "2026-12-16", "", "op", today=TODAY)
        self.assertEqual(ctx.exception.payload["message"], "No faculty selected.")

    def test_restore_turns_login_back_on(self):
        self.change("RETIRED")
        svc.restore([self.prof], "op", today=TODAY)
        self.assertEqual(self.account(self.prof), (True, "PRESENT"))
        latest = FacultyStatusChange.objects.order_by("-id").first()
        self.assertEqual((latest.status, latest.effective_from), ("IN_SERVICE", TODAY))
        self.assertEqual(ArchiveLog.objects.order_by("-id").first().action, "restore")

    def test_set_status_on_login_cut_faculty_allowed(self):
        self.change("RETIRED")
        svc.set_status(self.prof, "ON_LIEN", "", "2026-12-16", "", "op", today=TODAY)
        self.assertEqual(self.account(self.prof), (True, "PRESENT"))

    def test_today_is_ist(self):
        evening_utc = datetime.datetime(2026, 12, 15, 19, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(svc.today_ist(evening_utc), datetime.date(2026, 12, 16))


class ReviewFixTests(TestCase):
    """Final review: what decides, what is reported, and mismatches shown."""
    databases = {"default", "system_db"}

    def setUp(self):
        factory = ErpFactory(seed=10)
        self.prof = make_faculty(factory).username

    def change(self, status, date="2026-12-16"):
        return svc.change_status([self.prof], status, "", date, "", "op", today=TODAY)

    def set(self, status, date="2026-12-16"):
        return svc.set_status(self.prof, status, "", date, "", "op", today=TODAY)

    def active(self):
        return AuthUser.objects.get(username=self.prof).is_active

    def test_recut_after_restore_cuts_again(self):
        self.change("RETIRED")
        svc.restore([self.prof], "op", today=TODAY)
        result = self.change("RETIRED")
        self.assertFalse(self.active())
        self.assertIn("Login cut", result["message"])
        self.assertEqual(result["login"], "cut")

    def test_restore_after_same_day_mistake_restores(self):
        svc.restore([self.prof], "op", today=TODAY)
        self.change("RETIRED")
        result = svc.restore([self.prof], "op", today=TODAY)
        self.assertTrue(self.active())
        self.assertEqual(result["login"], "kept")
        self.change("RETIRED")
        self.set("IN_SERVICE")  # not refused: the deciding row is Retired
        self.assertTrue(self.active())

    def test_identical_to_deciding_row_still_refused(self):
        self.set("ON_LIEN")
        with self.assertRaises(ServiceError) as ctx:
            self.set("ON_LIEN")
        self.assertIn("already", ctx.exception.payload["message"])

    def test_identical_upcoming_refused_and_not_duplicated_in_bulk(self):
        self.set("RETIRED", date="2026-12-31")
        with self.assertRaises(ServiceError):
            self.set("RETIRED", date="2026-12-31")
        self.change("RETIRED", date="2026-12-31")
        self.assertEqual(FacultyStatusChange.objects.count(), 1)

    def test_backdated_change_reports_what_happened(self):
        self.set("IN_SERVICE")
        result = self.set("RESIGNED", date="2026-12-01")
        self.assertTrue(self.active())
        self.assertEqual(result["login"], "kept")
        self.assertNotIn("Login cut", result["message"])
        self.assertIn("still decides", result["message"])
        bulk = self.change("RETIRED", date="2026-12-02")
        self.assertTrue(self.active())
        self.assertEqual(bulk["login"], "kept")
        self.assertIn("still decides", bulk["message"])

    def test_identical_but_out_of_line_is_brought_in_line(self):
        FacultyStatusChange.objects.create(username=self.prof, status="RETIRED", effective_from="2026-12-10",
                                           applied_at=timezone.now())  # recorded under the old record-only rule
        row = next(r for r in svc.list_faculty()["results"] if r["username"] == self.prof)
        self.assertEqual((row["status"], row["can_login"], row["in_line"], row["pending"]),
                         ("RETIRED", True, False, False))
        result = self.set("RETIRED", date="2026-12-10")
        self.assertFalse(self.active())
        self.assertIn("Login cut", result["message"])
        self.assertEqual(FacultyStatusChange.objects.count(), 1)

    def test_usernames_must_be_a_list_of_names(self):
        with self.assertRaises(ServiceError):
            svc.change_status(self.prof, "RETIRED", "", "2026-12-16", "", "op", today=TODAY)
        result = svc.change_status([{"x": 1}, self.prof], "RETIRED", "", "2026-12-16", "", "op", today=TODAY)
        self.assertEqual((result["processed"], result["failed"]), ([self.prof], ["{'x': 1}"]))

    def test_unapplied_current_row_is_pending(self):
        FacultyStatusChange.objects.create(username=self.prof, status="RETIRED",
                                           effective_from=svc.today_ist().isoformat())
        row = next(r for r in svc.list_faculty()["results"] if r["username"] == self.prof)
        self.assertEqual((row["status"], row["pending"], row["in_line"]), ("RETIRED", True, False))


class ListTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        factory = ErpFactory(seed=9)
        self.prof = make_faculty(factory).username
        self.other = make_faculty(factory, department="ECE").username

    def row(self, username):
        return next(r for r in svc.list_faculty()["results"] if r["username"] == username)

    def test_list_includes_login_cut_with_upcoming(self):
        today = svc.today_ist()
        later = today + datetime.timedelta(days=15)
        svc.change_status([self.prof], "RETIRED", "", today.isoformat(), "", "op")
        svc.change_status([self.other], "RESIGNED", "", later.isoformat(), "", "op")
        prof, other = self.row(self.prof), self.row(self.other)
        self.assertEqual((prof["status"], prof["can_login"], prof["erp_status"]), ("RETIRED", False, "ARCHIVED"))
        self.assertIsNone(prof["upcoming"])
        self.assertEqual((other["status"], other["can_login"]), ("IN_SERVICE", True))
        upcoming = other["upcoming"]
        self.assertEqual((upcoming["status"], upcoming["status_label"], upcoming["effective_from"]),
                         ("RESIGNED", "Resigned", later.isoformat()))
        self.assertEqual(upcoming["id"], FacultyStatusChange.objects.get(username=self.other).id)

    def test_cancelled_upcoming_not_shown_and_marked_in_history(self):
        later = svc.today_ist() + datetime.timedelta(days=3)
        svc.change_status([self.prof], "RETIRED", "", later.isoformat(), "", "op")
        change = FacultyStatusChange.objects.get()
        svc.cancel_upcoming(change.id, "op")
        self.assertIsNone(self.row(self.prof)["upcoming"])
        self.assertEqual([h["cancelled"] for h in svc.history(self.prof)["results"]], [True])

    def test_login_cut_without_status_is_not_recorded(self):
        user = AuthUser.objects.get(username=self.prof)
        GlobalsExtrainfo.objects.filter(user=user).update(user_status="ALUMNI")
        AuthUser.objects.filter(pk=user.pk).update(is_active=False)
        row = self.row(self.prof)
        self.assertEqual((row["status"], row["status_label"], row["can_login"], row["erp_status"]),
                         ("NOT_RECORDED", "Status not recorded", False, "ALUMNI"))


class ApplyDueTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        factory = ErpFactory(seed=8)
        self.prof = make_faculty(factory).username
        self.other = make_faculty(factory, department="ECE").username

    def schedule(self, status, date, username=None):
        svc.change_status([username or self.prof], status, "", date, "", "op", today=TODAY)

    def active(self, username=None):
        return AuthUser.objects.get(username=username or self.prof).is_active

    def test_due_change_applied_once(self):
        self.schedule("RETIRED", "2026-12-31")
        self.assertEqual(svc.apply_due(today=datetime.date(2026, 12, 30)), 0)
        self.assertTrue(self.active())
        self.assertEqual(svc.apply_due(today=datetime.date(2026, 12, 31)), 1)
        self.assertFalse(self.active())
        self.assertEqual(svc.apply_due(today=datetime.date(2026, 12, 31)), 0)
        self.assertEqual(ArchiveLog.objects.count(), 1)
        self.assertEqual(ArchiveLog.objects.get().performed_by, "scheduler")

    def test_latest_effective_date_wins(self):
        self.schedule("RETIRED", "2026-12-20")
        self.schedule("ON_LIEN", "2026-12-18")
        self.assertEqual(svc.apply_due(today=datetime.date(2026, 12, 21)), 1)
        self.assertFalse(self.active())
        self.assertFalse(FacultyStatusChange.objects.filter(applied_at__isnull=True).exists())

    def test_failure_for_one_person_does_not_stop_others(self):
        self.schedule("RETIRED", "2026-12-20")
        self.schedule("RETIRED", "2026-12-20", username=self.other)
        real = svc.apply_login

        def flaky(faculty, status, operator):
            if faculty.id.user.username == self.prof:
                raise RuntimeError("boom")
            return real(faculty, status, operator)

        with mock.patch.object(svc, "apply_login", side_effect=flaky):
            changed = svc.apply_due(today=datetime.date(2026, 12, 20))
        self.assertEqual(changed, 1)
        self.assertFalse(self.active(self.other))
        self.assertTrue(self.active())
        self.assertIsNone(FacultyStatusChange.objects.get(username=self.prof).applied_at)

    def test_cancelled_change_never_applied(self):
        self.schedule("RETIRED", "2026-12-31")
        row = FacultyStatusChange.objects.get()
        svc.cancel_upcoming(row.id, "op", today=TODAY)
        self.assertEqual(svc.apply_due(today=datetime.date(2026, 12, 31)), 0)
        self.assertTrue(self.active())
        row.refresh_from_db()
        self.assertEqual(row.cancelled_by, "op")

    def test_cancel_refuses_applied_or_unknown(self):
        self.schedule("RETIRED", "2026-12-16")
        row = FacultyStatusChange.objects.get()
        with self.assertRaises(ServiceError) as ctx:
            svc.cancel_upcoming(row.id, "op", today=TODAY)
        self.assertEqual(ctx.exception.payload["message"], "Only an upcoming change can be cancelled.")
        with self.assertRaises(ServiceError) as ctx:
            svc.cancel_upcoming(999999, "op", today=TODAY)
        self.assertEqual(ctx.exception.status, 404)
        for bad in (None, "", "abc"):
            with self.assertRaises(ServiceError) as ctx:
                svc.cancel_upcoming(bad, "op", today=TODAY)
            self.assertEqual(ctx.exception.status, 400)


class FacultyStatusJobTests(TestCase):
    def test_job_registered_at_0005_ist(self):
        from .. import scheduler

        sched = mock.Mock()
        scheduler.register_faculty_status_job(sched)
        args, kwargs = sched.add_job.call_args
        self.assertEqual(kwargs["id"], "faculty_status_apply")
        trigger = args[1]
        fields = {f.name: str(f) for f in trigger.fields}
        self.assertEqual((fields["hour"], fields["minute"]), ("0", "5"))
        self.assertEqual(str(trigger.timezone), "Asia/Kolkata")
        self.assertGreaterEqual(kwargs["misfire_grace_time"], 6 * 3600)

    def test_scheduler_service_catches_up_and_registers_at_start(self):
        import os
        import tempfile

        from django.core.management import call_command

        from .. import scheduler
        from ..management.commands import run_backup_scheduler as command

        lock = os.path.join(tempfile.mkdtemp(), "scheduler.lock")
        with mock.patch.object(command, "BlockingScheduler") as blocking, \
                mock.patch.object(scheduler, "sync_jobs"), \
                mock.patch.object(scheduler, "run_faculty_status_job") as catch_up, \
                mock.patch.object(scheduler, "register_faculty_status_job") as register:
            call_command("run_backup_scheduler", lock_file=lock)
        catch_up.assert_called_once_with()
        register.assert_called_once_with(blocking.return_value)

    def test_job_never_raises(self):
        from .. import scheduler

        with mock.patch.object(svc, "apply_due", side_effect=RuntimeError("db down")), \
                self.assertLogs("api.scheduler", level="ERROR"):
            self.assertIsNone(scheduler.run_faculty_status_job())


class MigrationTests(TestCase):
    databases = {"default", "system_db"}

    def test_existing_rows_marked_applied_future_ones_left_upcoming(self):
        import importlib

        from django.apps import apps

        today = svc.today_ist()
        future = today + datetime.timedelta(days=10)
        for name, when in (("a1", "2026-07-01"), ("a2", today.isoformat()), ("a3", future.isoformat())):
            FacultyStatusChange.objects.create(username=name, status="ON_LIEN", effective_from=when, applied_at=None)
        migration = importlib.import_module("api.migrations.0013_facultystatuschange_applied_at")
        migration.mark_existing_applied(apps, None)
        for row in FacultyStatusChange.objects.filter(username__in=["a1", "a2"]):
            self.assertEqual(row.applied_at, row.created_at)
        self.assertIsNone(FacultyStatusChange.objects.get(username="a3").applied_at)


class ExpandedStatusTests(TestCase):
    """Statuses the institute lists use (Relieved) and other separations, and
    temporary statuses with a return date (On Deputation is a temporary freeze)."""
    databases = {"default", "system_db"}

    def setUp(self):
        self.prof = make_faculty(ErpFactory(seed=11))
        self.today = datetime.date(2026, 12, 16)

    def login(self):
        return AuthUser.objects.get(username=self.prof.username).is_active

    def row(self):
        return next(r for r in svc.list_faculty()["results"] if r["username"] == self.prof.username)

    def test_new_statuses_are_offered_and_cut_login(self):
        values = [o["value"] for o in svc.list_faculty()["options"]]
        for code in ("RELIEVED", "REPATRIATED", "TERMINATED", "TRANSFERRED"):
            self.assertIn(code, values)
            self.assertNotIn(code, svc.KEEPS_LOGIN)
        self.assertEqual(values[-1], "OTHER")
        svc.change_status([self.prof.username], "RELIEVED", "", "2026-12-16", "", "op", self.today)
        self.assertFalse(self.login())

    def test_deputation_with_return_date_comes_back_by_itself(self):
        result = svc.change_status([self.prof.username], "ON_DEPUTATION", "", "2026-12-16", "", "op",
                                   self.today, returns_on="2027-03-01")

        self.assertFalse(self.login())
        self.assertIn("Back In Service on 01-03-2027", result["message"])
        self.assertEqual(self.row()["upcoming"]["status"], "IN_SERVICE")
        self.assertEqual(self.row()["upcoming"]["effective_from"], "2027-03-01")

        svc.apply_due(today=datetime.date(2027, 3, 1))
        self.assertTrue(self.login())

    def test_deputation_without_return_date_stays_until_restored(self):
        svc.change_status([self.prof.username], "ON_DEPUTATION", "", "2026-12-16", "", "op", self.today)
        self.assertIsNone(self.row()["upcoming"])
        svc.restore([self.prof.username], "op", self.today)
        self.assertTrue(self.login())

    def test_return_date_only_for_temporary_statuses(self):
        with self.assertRaises(ServiceError) as ctx:
            svc.change_status([self.prof.username], "RESIGNED", "", "2026-12-16", "", "op",
                              self.today, returns_on="2027-03-01")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("Returns on", ctx.exception.payload["message"])
        self.assertTrue(self.login())

    def test_return_date_must_be_after_the_start(self):
        with self.assertRaises(ServiceError) as ctx:
            svc.change_status([self.prof.username], "ON_DEPUTATION", "", "2026-12-16", "", "op",
                              self.today, returns_on="2026-12-16")
        self.assertEqual(ctx.exception.status, 400)
        self.assertTrue(self.login())

    def test_temporary_statuses_are_listed_for_the_form(self):
        self.assertEqual(
            svc.TEMPORARY,
            frozenset({"ON_DEPUTATION", "ON_SABBATICAL", "ON_STUDY_LEAVE", "ON_EOL", "ON_LONG_LEAVE", "SUSPENDED"}))
        self.assertEqual(sorted(svc.list_faculty()["temporary"]), sorted(svc.TEMPORARY))

    def test_single_change_takes_a_return_date_too(self):
        result = svc.set_status(self.prof.username, "ON_DEPUTATION", "", "2026-12-16", "", "op",
                                self.today, returns_on="2027-03-01")
        self.assertIn("Back In Service on 01-03-2027", result["message"])
        self.assertEqual(result["row"]["upcoming"]["effective_from"], "2027-03-01")
        self.assertFalse(self.login())

    def test_change_endpoint_passes_the_return_date(self):
        from rest_framework.test import APIClient
        admin = User.objects.create_user("sysop", password="x", is_staff=True, is_superuser=True)
        client = APIClient()
        client.force_authenticate(admin)
        response = client.post(reverse("faculty-status-change"), {
            "usernames": [self.prof.username], "status": "ON_DEPUTATION",
            "effective_from": svc.today_ist().isoformat(),
            "returns_on": (svc.today_ist() + datetime.timedelta(days=30)).isoformat()}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.row()["upcoming"]["status"], "IN_SERVICE")
