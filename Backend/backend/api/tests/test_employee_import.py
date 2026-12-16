"""import_employees: bring faculty and staff in line with the institute's
employee lists. Dry run by default; --apply writes. All people are synthetic."""
import csv
import datetime
import io
import os
import tempfile
import warnings

from django.core import mail
from django.core.management import call_command
from django.test import TestCase

from iam.tests.erp_fixture import ErpFactory

from ..models import FacultyStatusChange
from ..models.erp import (AuthUser, GlobalsDesignation, GlobalsExtrainfo, GlobalsFaculty,
                          GlobalsHoldsdesignation, GlobalsModuleaccess, Staff)
from ..services import employee_import as imp
from ..services import faculty_status as svc

TODAY = datetime.date(2026, 12, 16)
COLUMNS = ["kind", "pf_no", "title", "name", "designation", "department", "gender", "email",
           "phone", "status", "source"]


def row(**values):
    base = {"kind": "faculty", "pf_no": "", "title": "Dr.", "name": "", "designation": "Professor",
            "department": "CSE", "gender": "M", "email": "", "phone": "", "status": "IN_SERVICE",
            "source": "test"}
    base.update(values)
    return base


class ImportTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        self.factory = ErpFactory(seed=31)
        for name in ("CSE", "ME", "Natural Science", "Liberal Arts"):
            self.factory.department(name)
        for name in ("Professor", "Associate Professor", "Assistant Professor"):
            GlobalsDesignation.objects.create(name=name, full_name=name, type="academic", basic=True,
                                              category="faculty")

    def person(self, kind="faculty", username=None, email=None, first="Asha", last="Verma",
               designation=None, active=True):
        user = self.factory.account(username=username, active=active)
        AuthUser.objects.filter(pk=user.pk).update(first_name=first, last_name=last,
                                                   email=email or f"{user.username}@iiitdmj.ac.in")
        self.factory._profile(user, kind, "CSE")
        extra = GlobalsExtrainfo.objects.get(user_id=user.id)
        (Staff if kind == "staff" else GlobalsFaculty).objects.create(id=extra)
        if designation:
            GlobalsHoldsdesignation.objects.create(
                user_id=user.id, working_id=user.id,
                designation=GlobalsDesignation.objects.get(name=designation))
        return AuthUser.objects.get(pk=user.pk)

    def run_import(self, rows, apply=False):
        return imp.run(rows, apply=apply, operator="op", today=TODAY)

    def extra(self, user):
        return GlobalsExtrainfo.objects.get(user_id=user.id)

    def held(self, user):
        return sorted(GlobalsHoldsdesignation.objects.filter(user_id=user.id)
                      .values_list("designation__name", flat=True))

    # -- matching -------------------------------------------------------------
    def test_matches_by_email_and_fills_the_pf_number(self):
        prof = self.person(username="averma", designation="Assistant Professor")
        result = self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in",
                                      designation="Associate Professor", phone="9425000001")],
                                 apply=True)
        self.assertEqual(result["plans"][0].match_by, "email")
        extra = self.extra(prof)
        self.assertEqual(extra.pf_no, "41")
        self.assertEqual(extra.phone_no, 9425000001)
        self.assertEqual(self.held(prof), ["Associate Professor"])

    def test_matches_by_pf_number_first(self):
        prof = self.person(username="averma")
        GlobalsExtrainfo.objects.filter(user_id=prof.id).update(pf_no="41")
        result = self.run_import([row(pf_no="41", name="Someone Else", email="other@iiitdmj.ac.in")])
        self.assertEqual(result["plans"][0].user.username, "averma")
        self.assertEqual(result["plans"][0].match_by, "PF No.")

    def test_matches_by_username_when_the_email_differs(self):
        prof = self.person(username="averma", email="old@example.invalid")
        result = self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in")],
                                 apply=True)
        self.assertEqual(result["plans"][0].match_by, "username")
        self.assertEqual(AuthUser.objects.get(pk=prof.pk).email, "averma@iiitdmj.ac.in")

    def test_name_only_match_is_flagged(self):
        self.person(username="averma")
        result = self.run_import([row(pf_no="41", name="Dr Asha  Verma", email="asha.v@gmail.com")])
        plan = result["plans"][0]
        self.assertEqual(plan.match_by, "name")
        self.assertIn("matched by name only", result["report"])

    # -- what is and is not changed --------------------------------------------
    def test_names_are_not_overwritten_only_reported(self):
        prof = self.person(username="averma", first="Asha", last="V.")
        result = self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in")],
                                 apply=True)
        self.assertEqual(AuthUser.objects.get(pk=prof.pk).last_name, "V.")
        self.assertIn('name in Fusion is "Asha V."', result["report"])

    def test_institute_email_is_not_replaced_by_a_personal_one(self):
        prof = self.person(username="averma")
        GlobalsExtrainfo.objects.filter(user_id=prof.id).update(pf_no="41")
        self.run_import([row(pf_no="41", name="Asha Verma", email="asha.v@gmail.com")], apply=True)
        self.assertEqual(AuthUser.objects.get(pk=prof.pk).email, "averma@iiitdmj.ac.in")

    def test_department_title_and_gender_follow_the_list(self):
        prof = self.person(username="averma")
        self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in",
                             department="Libral Arts", title="Prof.", gender="F")], apply=True)
        extra = self.extra(prof)
        self.assertEqual(extra.department.name, "Liberal Arts")
        self.assertEqual(extra.title, "Professor")
        self.assertEqual(extra.sex, "F")

    def test_pf_number_held_by_someone_else_is_a_problem(self):
        other = self.person(username="other1")
        GlobalsExtrainfo.objects.filter(user_id=other.id).update(pf_no="41")
        prof = self.person(username="averma")
        GlobalsExtrainfo.objects.filter(user_id=prof.id).update(pf_no="99")
        result = self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in")])
        # PF 41 matches "other1" first; averma is untouched.
        self.assertEqual(result["plans"][0].user.username, "other1")

    def test_a_student_is_never_changed(self):
        student = self.factory.student(roll_no="22bcs001")
        AuthUser.objects.filter(pk=student.pk).update(email="22bcs001@iiitdmj.ac.in")
        result = self.run_import([row(pf_no="41", name="X Y", email="22bcs001@iiitdmj.ac.in")],
                                 apply=True)
        self.assertIn("student", result["plans"][0].problem)
        self.assertIsNone(self.extra(student).pf_no)

    def test_staff_in_fusion_listed_as_faculty_is_a_problem(self):
        self.person(kind="staff", username="averma")
        result = self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in")])
        self.assertIn("staff in Fusion", result["plans"][0].problem)

    def test_staff_access_role_from_the_list_is_not_granted(self):
        GlobalsDesignation.objects.create(name="Deputy Registrar", full_name="Deputy Registrar",
                                          type="administrative", basic=False)
        flags = {f.name: False for f in GlobalsModuleaccess._meta.fields
                 if f.get_internal_type() == "BooleanField"}
        flags["examinations"] = True  # an access role opens at least one module
        GlobalsModuleaccess.objects.create(designation="Deputy Registrar", **flags)
        clerk = self.person(kind="staff", username="dreg")
        result = self.run_import([row(kind="staff", pf_no="900", name="Asha Verma", email="dreg@iiitdmj.ac.in",
                                      designation="Deputy Registrar", gender="", department="")],
                                 apply=True)
        self.assertEqual(self.held(clerk), [])
        self.assertIn("gives module access", result["report"])

    def test_new_staff_with_an_access_role_is_created_without_it(self):
        GlobalsDesignation.objects.create(name="Deputy Registrar", full_name="Deputy Registrar",
                                          type="administrative", basic=False)
        flags = {f.name: False for f in GlobalsModuleaccess._meta.fields
                 if f.get_internal_type() == "BooleanField"}
        flags["examinations"] = True  # an access role opens at least one module
        GlobalsModuleaccess.objects.create(designation="Deputy Registrar", **flags)
        self.run_import([row(kind="staff", pf_no="901", title="Mr.", name="Raj Kumar", gender="", department="",
                             email="rkumar@iiitdmj.ac.in", designation="Deputy Registrar")], apply=True)
        self.assertEqual(self.held(AuthUser.objects.get(username="rkumar")), [])

    # -- review fixes ------------------------------------------------------------
    def test_non_basic_faculty_designation_never_removes_the_basic_one(self):
        prof = self.person(username="averma", designation="Professor")
        result = self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in",
                                      designation="Visiting Faculty")], apply=True)
        self.assertEqual(self.held(prof), ["Professor"])
        self.assertIn("Visiting Faculty is not a faculty designation", result["report"])

    def test_name_only_match_is_not_applied_without_the_flag(self):
        prof = self.person(username="averma")
        result = self.run_import([row(pf_no="41", name="Asha Verma", email="asha.v@gmail.com",
                                      status="RETIRED")], apply=True)
        self.assertIn("--accept-name-matches", result["plans"][0].problem)
        self.assertTrue(AuthUser.objects.get(pk=prof.pk).is_active)
        accepted = imp.run([row(pf_no="41", name="Asha Verma", email="asha.v@gmail.com",
                                status="RETIRED")], apply=True, operator="op", today=TODAY,
                           accept_name_matches=True)
        self.assertEqual(accepted["plans"][0].problem, "")
        self.assertFalse(AuthUser.objects.get(pk=prof.pk).is_active)

    def test_status_is_normalised_and_checked(self):
        self.person(username="averma")
        same = self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in",
                                    status=" in_service ")])
        self.assertIsNone(same["plans"][0].status_change)
        blank = self.run_import([row(pf_no="194", name="Ravi Mishra", email="rmishra@iiitdmj.ac.in",
                                     status="")], apply=True)
        self.assertEqual(blank["plans"][0].problem, "")
        self.assertTrue(AuthUser.objects.get(username="rmishra").is_active)
        bad = self.run_import([row(pf_no="195", name="Ravi Rao", email="rrao@iiitdmj.ac.in",
                                   status="On leave")])
        self.assertIn("unknown status", bad["plans"][0].problem)

    def test_staff_basic_designation_conflict_is_caught_at_planning(self):
        GlobalsDesignation.objects.create(name="Registrar", full_name="Registrar", type="administrative",
                                          basic=True, category="staff")
        GlobalsDesignation.objects.create(name="Compounder", full_name="Compounder", type="administrative",
                                          basic=True, category="staff")
        clerk = self.person(kind="staff", username="reg1", designation="Compounder")
        result = self.run_import([row(kind="staff", pf_no="900", name="Asha Verma", email="reg1@iiitdmj.ac.in",
                                      designation="Registrar", gender="", department="")], apply=True)
        self.assertEqual(self.held(clerk), ["Compounder"])
        self.assertIn("already holds the basic designation Compounder", result["report"])

    def test_two_rows_for_one_person_skip_the_second(self):
        self.person(username="averma")
        result = self.run_import([
            row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in", status="RESIGNED"),
            row(pf_no="", name="Asha Verma", email="averma@iiitdmj.ac.in", status="RESIGNED"),
        ], apply=True)
        self.assertEqual(result["plans"][0].problem, "")
        self.assertIn("same person as an earlier row", result["plans"][1].problem)
        self.assertEqual(result["failed"], [])

    def test_long_pf_number_is_a_problem(self):
        result = self.run_import([row(pf_no="1" * 21, name="Ravi Mishra", email="rmishra@iiitdmj.ac.in")])
        self.assertIn("PF No. is longer than 20", result["plans"][0].problem)

    def test_lower_case_gender_gives_the_right_title(self):
        self.run_import([row(pf_no="194", title="", name="Ravi Mishra", gender="m",
                             email="rmishra@iiitdmj.ac.in")], apply=True)
        self.assertEqual(GlobalsExtrainfo.objects.get(id="rmishra").title, "Mr.")

    def test_designation_with_no_module_switched_on_is_assigned(self):
        flags = {f.name: False for f in GlobalsModuleaccess._meta.fields
                 if f.get_internal_type() == "BooleanField"}
        GlobalsDesignation.objects.create(name="Driver", full_name="Driver", type="administrative", basic=False)
        GlobalsModuleaccess.objects.create(designation="Driver", **flags)
        clerk = self.person(kind="staff", username="drv1")
        self.run_import([row(kind="staff", pf_no="901", name="Asha Verma", email="drv1@iiitdmj.ac.in",
                             designation="Driver", gender="", department="")], apply=True)
        self.assertEqual(self.held(clerk), ["Driver"])

    def test_title_that_flips_gender_is_reported_not_changed(self):
        clerk = self.person(kind="staff", username="ppatel")
        GlobalsExtrainfo.objects.filter(user_id=clerk.id).update(title="Mrs.", sex="F")
        result = self.run_import([row(kind="staff", pf_no="902", title="Mr.", name="Asha Verma",
                                      email="ppatel@iiitdmj.ac.in", designation="Clerk", gender="",
                                      department="")], apply=True)
        self.assertEqual(self.extra(clerk).title, "Mrs.")
        self.assertIn("title Mr. in the list does not match", result["report"])

    # -- status -----------------------------------------------------------------
    def test_status_from_the_list_is_recorded_and_cuts_login(self):
        prof = self.person(username="averma")
        self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in",
                             status="RESIGNED")], apply=True)
        change = FacultyStatusChange.objects.get(username="averma")
        self.assertEqual((change.status, change.effective_from), ("RESIGNED", TODAY))
        self.assertEqual(change.remarks, "Institute employee list 16-12-2026")
        self.assertFalse(AuthUser.objects.get(pk=prof.pk).is_active)

    def test_same_status_is_skipped(self):
        self.person(username="averma")
        result = self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in")],
                                 apply=True)
        self.assertFalse(FacultyStatusChange.objects.filter(username="averma").exists())
        self.assertIsNone(result["plans"][0].status_change)

    # -- creating ---------------------------------------------------------------
    def test_missing_faculty_is_created_without_email(self):
        result = self.run_import([row(pf_no="194", title="Dr.", name="Ravi Kant Mishra",
                                      email="rkmishra@iiitdmj.ac.in", designation="Assistant Professor, Gr. II",
                                      department="ME", phone="9000000001")], apply=True)
        self.assertTrue(result["plans"][0].create)
        user = AuthUser.objects.get(username="rkmishra")
        self.assertEqual((user.first_name, user.last_name), ("Ravi Kant", "Mishra"))
        self.assertTrue(user.is_active)
        self.assertFalse(user.password.startswith("pbkdf2"))  # unusable until Reset Password
        extra = self.extra(user)
        self.assertEqual((extra.pf_no, extra.user_type, extra.department.name), ("194", "faculty", "ME"))
        self.assertTrue(GlobalsFaculty.objects.filter(id=extra).exists())
        self.assertEqual(self.held(user), ["Assistant Professor"])
        self.assertEqual(svc.list_faculty()["results"][0]["status"], "IN_SERVICE")
        self.assertEqual(mail.outbox, [])

    def test_created_account_times_are_timezone_aware(self):
        # A naive datetime makes Django warn and, with TIME_ZONE != UTC, store a shifted time.
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            result = self.run_import([row(pf_no="195", name="Nisha Rao", email="nrao@iiitdmj.ac.in",
                                          designation="Assistant Professor")], apply=True)
        self.assertEqual([p.problem for p in result["failed"]], [])
        user = AuthUser.objects.get(username="nrao")
        self.assertIsNotNone(user.date_joined.tzinfo)
        self.assertIsNotNone(self.extra(user).date_modified.tzinfo)

    def test_updated_profile_time_is_timezone_aware(self):
        prof = self.person(username="averma", designation="Assistant Professor")
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            result = self.run_import([row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in",
                                          designation="Assistant Professor", phone="9425000001")],
                                     apply=True)
        self.assertEqual([p.problem for p in result["failed"]], [])
        self.assertIsNotNone(self.extra(prof).date_modified.tzinfo)

    def test_missing_relieved_staff_is_created_with_login_cut(self):
        self.run_import([row(kind="staff", pf_no="1018", title="Mr.", name="Mohan Lal", gender="",
                             department="", email="mlal@iiitdmj.ac.in", designation="Senior Technician",
                             status="RELIEVED")], apply=True)
        user = AuthUser.objects.get(username="mlal")
        self.assertFalse(user.is_active)
        self.assertEqual(self.extra(user).sex, "M")
        self.assertTrue(Staff.objects.filter(id=self.extra(user)).exists())
        designation = GlobalsDesignation.objects.get(name="Senior Technician")
        self.assertEqual((designation.basic, designation.category), (False, "staff"))
        self.assertEqual(self.held(user), ["Senior Technician"])
        self.assertEqual(FacultyStatusChange.objects.get(username="mlal").status, "RELIEVED")

    def test_missing_person_with_gmail_is_not_created(self):
        result = self.run_import([row(pf_no="196", name="Kiran Rao", email="kiran.rao@gmail.com")],
                                 apply=True)
        self.assertIn("needs an email decision", result["plans"][0].problem)
        self.assertFalse(AuthUser.objects.filter(email="kiran.rao@gmail.com").exists())

    # -- dry run and the command ------------------------------------------------
    def test_dry_run_writes_nothing(self):
        prof = self.person(username="averma")
        result = self.run_import([
            row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in", status="RESIGNED"),
            row(pf_no="194", name="Ravi Mishra", email="rmishra@iiitdmj.ac.in"),
        ])
        self.assertIsNone(self.extra(prof).pf_no)
        self.assertTrue(AuthUser.objects.get(pk=prof.pk).is_active)
        self.assertFalse(AuthUser.objects.filter(username="rmishra").exists())
        self.assertFalse(FacultyStatusChange.objects.exists())
        self.assertIn("DRY RUN", result["report"])

    def test_command_reads_the_csv(self):
        self.person(username="averma")
        handle, path = tempfile.mkstemp(suffix=".csv")
        with os.fdopen(handle, "w", newline="") as f:
            writer = csv.DictWriter(f, COLUMNS)
            writer.writeheader()
            writer.writerow(row(pf_no="41", name="Asha Verma", email="averma@iiitdmj.ac.in"))
        out = io.StringIO()
        try:
            call_command("import_employees", path, "--apply", stdout=out)
        finally:
            os.remove(path)
        self.assertIn("UPDATE", out.getvalue())
        self.assertEqual(GlobalsExtrainfo.objects.get(id="averma").pf_no, "41")
