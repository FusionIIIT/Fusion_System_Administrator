"""Plain-language names for logged requests (User activity tab)."""
from django.test import SimpleTestCase

from ..logs.actions import describe
from ..logs.audit_queries import audit_value


class DescribeTests(SimpleTestCase):
    def test_known_action_with_course_subject(self):
        self.assertEqual(describe("POST", "/examination/api/upload_grades_prof/?course=cs3011"),
                         {"module": "Examination", "action": "Upload grades", "subject": "CS3011"})

    def test_roll_number_in_path_and_split_name(self):
        self.assertEqual(describe("PATCH", "/academic-procedures/api/student/23BCS265/updateProfile/"),
                         {"module": "Academic procedures", "action": "Update profile", "subject": "23BCS265"})

    def test_unknown_segment_is_split_and_sentence_cased(self):
        self.assertEqual(describe("POST", "/programme_curriculum/api/addCourseSlot/")["action"], "Add course slot")
        self.assertEqual(describe("DELETE", "/aims/api/delete-calendar_event/")["action"], "Delete calendar event")

    def test_account_paths_and_unknown_modules(self):
        self.assertEqual(describe("POST", "/api/auth/password-change/")["module"], "Account")
        self.assertEqual(describe("POST", "/newthing/api/do_it/")["module"], "Newthing")

    def test_system_admin_paths(self):
        self.assertEqual(describe("POST", "/sysadmin/api/faculty-status/set/", app="sysadmin"),
                         {"module": "System Admin", "action": "Faculty status set", "subject": ""})

    def test_numeric_ids_are_skipped_for_the_action(self):
        self.assertEqual(describe("PUT", "/examination/api/grades/412/")["action"], "Grades")

    def test_empty_path(self):
        self.assertEqual(describe("POST", ""), {"module": "Account", "action": "", "subject": ""})


class AuditValueTests(SimpleTestCase):
    def test_masked_values_read_as_on_the_page(self):
        self.assertEqual(audit_value("***"), "hidden")
        self.assertEqual(audit_value({"last4": "9012", "sha256": "x"}), "••••9012")
        self.assertEqual(audit_value({"changed": True, "bytes": 48213, "sha256": "y"}), "file changed (48213 bytes)")
        self.assertEqual(audit_value({"truncated": True, "bytes": 9000, "sha256": "z"}), "long text changed (9000 chars)")
        self.assertEqual(audit_value(None), "empty")
        self.assertEqual(audit_value(True), "yes")
        self.assertEqual(audit_value("B"), "B")
