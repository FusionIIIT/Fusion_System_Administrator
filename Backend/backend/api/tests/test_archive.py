"""Moving students to alumni keeps their login; archiving switches it off.
All data is synthetic."""
from django.test import TestCase

from iam.tests.erp_fixture import ErpFactory

from ..models import ArchiveLog, FacultyStatusChange
from ..models.erp import (AuthUser, Batch, Curriculum, Discipline, GlobalsExtrainfo, GlobalsFaculty,
                          Programme, Student)
from ..services import archive


class ArchiveTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        factory = self.factory = ErpFactory(seed=3)
        ug = Programme.objects.create(category="UG", name="B.Tech", programme_begin_year=2021)
        curriculum = Curriculum.objects.create(programme=ug, name="B.Tech CSE", no_of_semester=8)
        discipline = Discipline.objects.create(name="Computer Science", acronym="CSE")
        batch = Batch.objects.create(name="B.Tech", discipline=discipline, year=2021,
                                     curriculum=curriculum)
        for roll in ("21BCS001", "21BCS002"):
            factory.student(roll_no=roll)
            Student.objects.create(id=GlobalsExtrainfo.objects.get(id=roll), programme="B.Tech",
                                   batch=2021, batch_id=batch, category="GEN")

    def state(self, roll):
        user = AuthUser.objects.get(username=roll)
        return GlobalsExtrainfo.objects.get(user=user).user_status, user.is_active

    def test_alumni_keeps_login(self):
        result = archive.archive_users(["21BCS001"], "student", "alumni", "operator")
        self.assertEqual(self.state("21BCS001"), ("ALUMNI", True))
        self.assertEqual(result["message"],
                         "1 student(s) moved to alumni. They keep their login, read-only.")
        log = ArchiveLog.objects.get(username="21BCS001")
        self.assertEqual((log.action, log.previous_status, log.new_status),
                         ("alumni", "PRESENT", "ALUMNI"))

    def test_archive_deactivates(self):
        result = archive.archive_users(["21BCS001"], "student", "archive", "operator")
        self.assertEqual(self.state("21BCS001"), ("ARCHIVED", False))
        self.assertEqual(result["message"], "1 student(s) archived and deactivated.")

    def test_alumni_listed_under_the_archived_tab(self):
        archive.archive_users(["21BCS001"], "student", "alumni", "operator")
        archived = [r["username"] for r in archive.list_people("student", True)["results"]]
        active = [r["username"] for r in archive.list_people("student", False)["results"]]
        self.assertEqual((archived, active), (["21BCS001"], ["21BCS002"]))

    def test_restore_sets_present(self):
        archive.archive_users(["21BCS001"], "student", "alumni", "operator")
        archive.restore_users(["21BCS001"], "student", "operator")
        self.assertEqual(self.state("21BCS001"), ("PRESENT", True))

    def test_faculty_archive_action_refused(self):
        prof = self.factory.employee(kind="faculty", department="CSE")
        for action in ("archive", "alumni"):
            with self.assertRaises(archive.ServiceError) as ctx:
                archive.archive_users([prof.username], "faculty", action, "operator")
            self.assertEqual(ctx.exception.payload["message"], "Use Change status for faculty.")
        self.assertEqual(self.state(prof.username), ("PRESENT", True))

    def test_alumni_without_status_listed_as_not_recorded(self):
        prof = self.factory.employee(kind="faculty", department="CSE")
        GlobalsFaculty.objects.create(id=GlobalsExtrainfo.objects.get(user=prof))
        GlobalsExtrainfo.objects.filter(user=prof).update(user_status="ALUMNI")
        AuthUser.objects.filter(pk=prof.pk).update(is_active=False)
        listing = archive.list_people("faculty", archived=True)
        self.assertEqual(listing["options"][0], {"value": "IN_SERVICE", "label": "In Service"})
        self.assertNotIn("options", archive.list_people("student"))
        row = listing["results"][0]
        self.assertEqual((row["username"], row["status"], row["erp_status"], row["can_login"]),
                         (prof.username, "NOT_RECORDED", "ALUMNI", False))
        result = archive.restore_users([prof.username], "faculty", "operator")
        self.assertEqual(self.state(prof.username), ("PRESENT", True))
        self.assertEqual(FacultyStatusChange.objects.get(username=prof.username).status, "IN_SERVICE")
        self.assertIn("restored", result["message"])

    # Withdrawn students belong to Fusion's Student Status page.

    def withdraw(self, roll):
        GlobalsExtrainfo.objects.filter(id=roll).update(user_status="WITHDRAWN")

    def test_withdrawn_are_listed_under_archived(self):
        self.withdraw("21BCS001")
        archived = [r["username"] for r in archive.list_people("student", True)["results"]]
        self.assertEqual(archived, ["21BCS001"])

    def test_mark_alumni_skips_withdrawn(self):
        self.withdraw("21BCS001")
        result = archive.archive_users(["21BCS001", "21BCS002"], "student", "alumni", "operator")
        self.assertEqual((result["processed"], result["skipped"]), (["21BCS002"], ["21BCS001"]))
        self.assertEqual(self.state("21BCS001"), ("WITHDRAWN", True))
        self.assertIn("1 student(s) skipped: withdrawn in Fusion.", result["message"])
        self.assertNotIn("re-admit", result["message"])

    def test_restore_refuses_withdrawn(self):
        self.withdraw("21BCS001")
        result = archive.restore_users(["21BCS001"], "student", "operator")
        self.assertEqual((result["processed"], result["skipped"]), ([], ["21BCS001"]))
        self.assertEqual(self.state("21BCS001"), ("WITHDRAWN", True))
        self.assertIn("re-admit them in Fusion", result["message"])
