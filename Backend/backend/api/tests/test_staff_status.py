"""Archive Staff: non-teaching staff have the same statuses and login rule as
faculty (only In Service and On Lien keep login). All data is synthetic."""
import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from iam.tests.erp_fixture import ErpFactory

from ..models import ArchiveLog, FacultyStatusChange
from ..models.erp import AuthUser, GlobalsExtrainfo, GlobalsFaculty, Staff
from ..services import archive
from ..services import faculty_status as svc

TODAY = datetime.date(2026, 12, 16)


def make(factory, kind):
    user = factory.employee(kind=kind, department="CSE")
    extra = GlobalsExtrainfo.objects.get(user=user)
    (Staff if kind == "staff" else GlobalsFaculty).objects.create(id=extra)
    return user


class StaffStatusTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        factory = ErpFactory(seed=21)
        self.clerk = make(factory, "staff")
        self.prof = make(factory, "faculty")

    def active(self, user):
        return AuthUser.objects.get(pk=user.pk).is_active

    def test_staff_list_has_only_staff(self):
        names = [r["username"] for r in svc.list_faculty(kind="staff")["results"]]
        self.assertEqual(names, [self.clerk.username])
        self.assertNotIn(self.clerk.username, [r["username"] for r in svc.list_faculty()["results"]])

    def test_relieved_staff_lose_login_and_the_log_says_staff(self):
        result = svc.change_status([self.clerk.username], "RELIEVED", "", "2026-12-16", "", "op", TODAY,
                                   kind="staff")
        self.assertEqual(result["processed"], [self.clerk.username])
        self.assertIn("1 staff marked Relieved", result["message"])
        self.assertFalse(self.active(self.clerk))
        self.assertEqual(ArchiveLog.objects.get(username=self.clerk.username).user_type, "staff")

    def test_kinds_do_not_mix(self):
        result = svc.change_status([self.prof.username], "RETIRED", "", "2026-12-16", "", "op", TODAY,
                                   kind="staff")
        self.assertEqual(result["failed"], [self.prof.username])
        self.assertTrue(self.active(self.prof))

    def test_restore_staff(self):
        svc.change_status([self.clerk.username], "SUSPENDED", "", "2026-12-16", "", "op", TODAY, kind="staff")
        result = svc.restore([self.clerk.username], "op", TODAY, kind="staff")
        self.assertIn("1 staff restored", result["message"])
        self.assertTrue(self.active(self.clerk))

    def test_nightly_job_applies_staff_changes(self):
        svc.change_status([self.clerk.username], "RETIRED", "", "2027-01-31", "", "op", TODAY, kind="staff")
        self.assertTrue(self.active(self.clerk))
        self.assertEqual(svc.apply_due(today=datetime.date(2027, 1, 31)), 1)
        self.assertFalse(self.active(self.clerk))

    def test_archive_list_and_restore_for_staff(self):
        svc.change_status([self.clerk.username], "RELIEVED", "", "2026-12-16", "", "op", TODAY, kind="staff")
        cut = archive.list_people("staff", "archived", {})
        self.assertEqual([r["username"] for r in cut["results"]], [self.clerk.username])
        self.assertEqual(cut["results"][0]["status"], "RELIEVED")
        self.assertTrue(cut["options"])
        archive.restore_users([self.clerk.username], "staff", "op")
        self.assertTrue(self.active(self.clerk))

    def test_endpoints_take_the_kind(self):
        admin = User.objects.create_user("sysop", password="x", is_staff=True, is_superuser=True)
        client = APIClient()
        client.force_authenticate(admin)
        listed = client.get(reverse("faculty-status-list"), {"kind": "staff"}).json()
        self.assertEqual([r["username"] for r in listed["results"]], [self.clerk.username])
        response = client.post(reverse("faculty-status-change"), {
            "kind": "staff", "usernames": [self.clerk.username], "status": "RELIEVED",
            "effective_from": svc.today_ist().isoformat()}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(self.active(self.clerk))
        bad = client.get(reverse("faculty-status-list"), {"kind": "student"})
        self.assertEqual(bad.status_code, 400)


class PfNumberOnArchiveTests(TestCase):
    databases = {"default", "system_db"}

    def test_archive_rows_carry_the_pf_number(self):
        factory = ErpFactory(seed=22)
        clerk = make(factory, "staff")
        prof = make(factory, "faculty")
        GlobalsExtrainfo.objects.filter(user_id=clerk.id).update(pf_no="1018")
        staff_rows = archive.list_people("staff", False, {})["results"]
        self.assertEqual(staff_rows[0]["pf_no"], "1018")
        faculty_rows = archive.list_people("faculty", False, {})["results"]
        self.assertEqual(faculty_rows[0]["username"], prof.username)
        self.assertEqual(faculty_rows[0]["pf_no"], "")


class ReviewFixTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        factory = ErpFactory(seed=23)
        self.clerk = make(factory, "staff")
        self.prof = make(factory, "faculty")

    def test_a_later_status_cancels_the_scheduled_return(self):
        svc.set_status(self.prof.username, "ON_DEPUTATION", "", "2026-12-16", "", "op", TODAY,
                       returns_on="2027-03-01")
        svc.set_status(self.prof.username, "TERMINATED", "", "2026-12-20", "", "op", TODAY)
        svc.apply_due(today=datetime.date(2027, 3, 1))
        self.assertFalse(AuthUser.objects.get(pk=self.prof.pk).is_active)
        back = FacultyStatusChange.objects.get(username=self.prof.username, status="IN_SERVICE")
        self.assertIsNotNone(back.cancelled_at)

    def test_restore_cancels_the_scheduled_return(self):
        svc.change_status([self.clerk.username], "SUSPENDED", "", "2026-12-16", "", "op", TODAY,
                          returns_on="2027-01-10", kind="staff")
        svc.restore([self.clerk.username], "op", TODAY, kind="staff")
        self.assertIsNone(svc.list_faculty(kind="staff")["results"][0]["upcoming"])

    def test_cancel_is_scoped_by_kind(self):
        svc.set_status(self.prof.username, "RETIRED", "", "2027-06-30", "", "op", TODAY)
        change_id = svc.list_faculty()["results"][0]["upcoming"]["id"]
        with self.assertRaises(svc.ServiceError):
            svc.cancel_upcoming(change_id, "op", TODAY, kind="staff")
        svc.cancel_upcoming(change_id, "op", TODAY, kind="faculty")
        self.assertIsNone(svc.list_faculty()["results"][0]["upcoming"])

    def test_kind_that_is_not_text_is_a_400(self):
        with self.assertRaises(svc.ServiceError):
            svc.list_faculty(kind=["staff"])
