"""The User activity, data changes and record history endpoints.

All data is synthetic.
"""
import datetime

from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from iam.tests.erp_fixture import ErpFactory

from ..logs.audit_source import link
from ..models import AuditChange, UserAction
from ..models.erp import Course, StudentGrade

DB = "system_db"


class AuditApiTests(APITestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        staff = User.objects.create_user(username="operator", password="x", is_staff=True)
        self.client.force_authenticate(user=staff)
        self.factory = ErpFactory(seed=51)
        self.fac = self.factory.employee(kind="faculty", department="CSE")
        self.fac.first_name, self.fac.last_name = "Asha", "Rao"
        self.fac.save()
        self.student = self.factory.student(roll_no="23BCS265")
        self.now = timezone.now()
        self.seq = 0
        self.action(self.fac.username, "login", role="")
        self.action(self.fac.username, "write", role="HOD (CSE)", status=200, request_id="r1",
                    path="/examination/api/upload_grades_prof/?course=CS3011")
        self.action(self.fac.username, "write", role="Dean Academic", verified=False, status=403,
                    path="/examination/api/validate_dean_submit/")
        self.action("23BCS265", "login_failed", ip="1.2.3.4")
        self.action("23BCS265", "write", role="student", status=500, path="/academic-procedures/api/x/")
        course = Course.objects.create(code="CS3011", name="Compilers", credit=4)
        self.grade = StudentGrade.objects.create(course_id=course, roll_no="23BCS265", grade="A")
        self.change("examination_student_grades", str(self.grade.id), {"grade": ["B", "A"]},
                    app="fusion_web", actor=self.fac.username, role="HOD (CSE)", request_id="r1")
        self.change("auth_user", str(self.student.id), {"first_name": ["x", "y"]}, app="fusion_sysadmin",
                    actor="operator", role="System Admin")
        self.change("auth_user", str(self.student.id), {"email": ["a", "b"]}, app="fusion_cmd:sync_admission_records")
        self.change("auth_user", str(self.student.id), {"password": ["***", "***"]}, app="psql",
                    db_user="postgres", client_addr="10.0.0.9")

    def action(self, user, kind, role="", verified=True, status=None, path="", ip="10.0.0.5", request_id=""):
        self.seq += 1
        return UserAction.objects.using(DB).create(
            ts=self.now - datetime.timedelta(minutes=10 - self.seq), app="fusion", kind=kind, user=user,
            role=role, role_verified=verified if role else None, method="POST" if kind == "write" else "",
            path=path, path_pattern=path.split("?")[0], status=status, ip=ip, request_id=request_id,
            source_cursor=f"c{self.seq}")

    def change(self, tbl, pk, changes, app="fusion_web", actor=None, role=None, request_id=None,
               db_user="fusion", client_addr=None):
        self.seq += 1
        prev = AuditChange.objects.using(DB).order_by("-id").values_list("hash", flat=True).first() or ""
        values = dict(staging_id=self.seq, at=self.now - datetime.timedelta(minutes=10 - self.seq), tbl=tbl,
                      op="U", record_pk=pk, changes=changes, actor=actor, role=role, role_verified=True,
                      request_id=request_id, app=app, db_user=db_user, client_addr=client_addr, txid=self.seq)
        return AuditChange.objects.using(DB).create(**values, prev_hash=prev, hash=link(prev, values))

    def get(self, name, **params):
        return self.client.get(reverse(name), params)

    # --- User activity ---------------------------------------------------
    def test_lists_actions_with_names_and_descriptions(self):
        data = self.get("logs-activity-users").json()
        self.assertEqual(data["count"], 5)
        upload = next(r for r in data["results"] if r["request_id"] == "r1")
        self.assertEqual((upload["name"], upload["user_type"], upload["module"], upload["action"],
                          upload["subject"], upload["result"], upload["changes_count"]),
                         ("Asha Rao", "faculty", "Examination", "Upload grades", "CS3011", "ok", 1))
        self.assertEqual(data["summary"], {"active_users": 2, "logins": 1, "changes": 3, "refused": 2})
        self.assertEqual((upload["method"], upload["path"]),
                         ("POST", "/examination/api/upload_grades_prof/?course=CS3011"))

    def test_filters(self):
        def users(**p):
            return [(r["user"], r["kind"]) for r in self.get("logs-activity-users", **p).json()["results"]]
        self.assertEqual(len(users(user=self.fac.username)), 3)
        self.assertEqual(users(role="Dean Academic"), [(self.fac.username, "write")])
        self.assertEqual(users(kind="login_failed"), [("23BCS265", "login_failed")])
        self.assertEqual(sorted(users(result="refused")),
                         sorted([("23BCS265", "login_failed"), (self.fac.username, "write")]))
        self.assertEqual(users(result="error"), [("23BCS265", "write")])
        self.assertEqual({u for u, _ in users(user_type="student")}, {"23BCS265"})
        self.assertEqual(len(users(module="Examination")), 2)
        self.assertEqual({u for u, _ in users(q="asha")}, {self.fac.username})

    def test_user_and_role_take_several_values(self):
        def users(**p):
            return sorted(r["user"] for r in self.get("logs-activity-users", **p).json()["results"])
        self.assertEqual(users(user=f"{self.fac.username},23BCS265"), sorted([self.fac.username] * 3 + ["23BCS265"] * 2))
        self.assertEqual(users(role="HOD (CSE),student"), sorted([self.fac.username, "23BCS265"]))
        self.assertEqual(self.get("logs-changes", actor=f"operator,{self.fac.username}").json()["count"], 2)

    def test_bad_params_are_400(self):
        self.assertEqual(self.get("logs-activity-users", result="weird").status_code, 400)
        self.assertEqual(self.get("logs-activity-users", kind="weird").status_code, 400)
        self.assertEqual(self.get("logs-activity-users", user_type="alien").status_code, 400)

    def test_csv(self):
        resp = self.get("logs-activity-users", export="csv")
        header = resp.content.decode().splitlines()[0]
        self.assertTrue(header.startswith("time_ist,app,user,name,user_type,role"))

    def test_person_card(self):
        self.factory.holds(self.fac, "HOD (CSE)")
        data = self.get("logs-activity-person", user=self.fac.username).json()
        self.assertEqual((data["name"], data["user_type"], data["roles_held"]), ("Asha Rao", "faculty", ["HOD (CSE)"]))
        self.assertEqual(data["counts"], {"logins": 1, "failed_logins": 0, "writes": 2, "refused": 1})
        self.assertEqual(data["ips"], [{"ip": "10.0.0.5", "count": 3}])
        self.assertEqual(sorted(data["by_role"], key=lambda r: r["role"]),
                         [{"role": "Dean Academic", "count": 1}, {"role": "HOD (CSE)", "count": 1}])
        self.assertIsNotNone(data["last_login"])

    def test_person_needs_user(self):
        self.assertEqual(self.get("logs-activity-person").status_code, 400)

    # --- Data changes ----------------------------------------------------
    def test_changes_sources_and_labels(self):
        rows = self.get("logs-changes").json()["results"]
        by_app = {r["source"]: r for r in rows}
        self.assertEqual(set(by_app), {"website", "sysadmin", "script", "outside"})
        grade = by_app["website"]
        self.assertEqual((grade["label"], grade["record"]), ("Grade", "23BCS265 · CS3011"))
        self.assertEqual(grade["changes"], [{"field": "grade", "label": "Grade", "old": "B", "new": "A"}])
        self.assertEqual(grade["source_text"], f"Website: {self.fac.username} as HOD (CSE)")
        self.assertEqual(by_app["sysadmin"]["source_text"], "System Admin: operator")
        self.assertEqual(by_app["script"]["source_text"], "Script: manage.py sync_admission_records")
        self.assertEqual(by_app["outside"]["source_text"], "Outside the website: psql as postgres from 10.0.0.9")
        self.assertEqual(by_app["sysadmin"]["record"], "23BCS265")

    def test_changes_filters(self):
        def count(**p):
            return self.get("logs-changes", **p).json()["count"]
        self.assertEqual(count(source="outside"), 1)
        self.assertEqual(count(tbl="auth_user"), 3)
        self.assertEqual(count(request_id="r1"), 1)
        self.assertEqual(count(actor="operator"), 1)
        self.assertEqual(count(db_user="postgres"), 1)
        self.assertEqual(self.get("logs-changes", source="nowhere").status_code, 400)

    def test_record_history_oldest_first(self):
        rows = self.get("logs-record-history", tbl="auth_user", pk=str(self.student.id)).json()["results"]
        self.assertEqual([r["source"] for r in rows], ["sysadmin", "script", "outside"])
        self.assertEqual(self.get("logs-record-history", tbl="auth_user").status_code, 400)

    def test_audit_health_endpoint(self):
        data = self.get("logs-audit-health").json()
        self.assertIn("warn", data)

    def test_staff_only(self):
        self.client.force_authenticate(user=User.objects.create_user(username="nobody", password="x"))
        for name in ("logs-activity-users", "logs-changes", "logs-audit-health"):
            self.assertEqual(self.get(name).status_code, 403)
