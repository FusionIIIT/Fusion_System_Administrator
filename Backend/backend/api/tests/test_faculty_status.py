"""Faculty service status is a record kept in system_db; it never touches the
ERP account. All data is synthetic."""
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APITestCase

from iam.tests.erp_fixture import ErpFactory

from ..models import FacultyStatusChange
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
        self.assertEqual(len(options), 14)

    def test_set_and_list_current(self):
        self.set(remarks="Order 12/2026")
        row = self.row(self.prof.username)
        self.assertEqual((row["status"], row["status_label"], row["effective_from"], row["changed_by"]),
                         ("ON_LIEN", "On Lien", "2026-07-01", "op"))
        self.assertEqual(FacultyStatusChange.objects.count(), 1)
        self.assertEqual(self.row(self.other.username)["status"], "IN_SERVICE")

    def test_latest_recorded_wins(self):
        self.set("ON_LIEN", date="2026-07-01")
        self.set("IN_SERVICE", date="2026-01-01")
        self.assertEqual(self.row(self.prof.username)["status"], "IN_SERVICE")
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

    def test_archived_faculty_excluded_and_refused(self):
        GlobalsExtrainfo.objects.filter(user=self.prof).update(user_status="ARCHIVED")
        AuthUser.objects.filter(pk=self.prof.pk).update(is_active=False)
        self.assertIsNone(self.row(self.prof.username))
        self.assertIn("archived", self.assertRefused(400, self.set))

    def test_never_touches_erp_status(self):
        self.set("RESIGNED")
        extra = GlobalsExtrainfo.objects.get(user=self.prof)
        self.assertEqual(extra.user_status, "PRESENT")
        self.assertTrue(AuthUser.objects.get(pk=self.prof.pk).is_active)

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


class MigrationTests(TestCase):
    databases = {"default", "system_db"}

    def test_existing_rows_marked_applied(self):
        import importlib

        from django.apps import apps

        for name in ("a1", "a2"):
            FacultyStatusChange.objects.create(username=name, status="ON_LIEN",
                                               effective_from="2026-07-01", applied_at=None)
        migration = importlib.import_module("api.migrations.0013_facultystatuschange_applied_at")
        migration.mark_existing_applied(apps, None)
        for row in FacultyStatusChange.objects.all():
            self.assertIsNotNone(row.applied_at)
            self.assertEqual(row.applied_at, row.created_at)
            self.assertIsNone(row.cancelled_at)
