"""Role history periods, labels, durations and the API (SQLite; rows are
inserted directly, as the trigger would write them). All data is synthetic."""
import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from iam.tests.erp_fixture import ErpFactory

from ..models.erp import RoleHistory
from ..services import role_history as svc

T0 = timezone.make_aware(datetime.datetime(2026, 1, 10, 9, 0))


def at(days=0, hours=0):
    return T0 + datetime.timedelta(days=days, hours=hours)


def event(action, username, role, when, app="fusion_sysadmin", actor="op", note="", user_id=None,
          recorded=None, working=None):
    return RoleHistory.objects.create(
        action=action, user_id=user_id if user_id is not None else abs(hash(username)) % 100000,
        username=username, designation_id=abs(hash(role)) % 1000, designation=role,
        working_id=None, working_username=working or username, changed_at=when,
        recorded_at=recorded or when, actor=actor, app=app, db_user="fusion", note=note)


class PeriodTests(TestCase):
    databases = {"default", "system_db"}

    def results(self, **kwargs):
        return svc.periods(**kwargs)["results"]

    def test_add_then_remove_makes_one_closed_period(self):
        event("assigned", "u1", "HOD", at(0))
        event("removed", "u1", "HOD", at(12), actor="op2")
        [p] = self.results()
        self.assertEqual((p["role"], p["assigned_at"], p["removed_at"]),
                         ("HOD", at(0).isoformat(), at(12).isoformat()))
        self.assertEqual((p["assigned_by"], p["removed_by"], p["duration"]),
                         ("System Admin: op", "System Admin: op2", "12 days"))
        self.assertTrue(p["assigned_exact"])

    def test_open_period_is_still_holding(self):
        event("assigned", "u1", "HOD", at(0))
        [p] = self.results()
        self.assertIsNone(p["removed_at"])
        self.assertEqual(p["removed_by"], "")

    def test_orphan_removed_has_unknown_start(self):
        event("removed", "u1", "HOD", at(3))
        [p] = self.results()
        self.assertIsNone(p["assigned_at"])
        self.assertEqual(p["assigned_by"], "unknown (before tracking)")
        self.assertEqual(p["duration"], "")

    def test_duplicate_assigned_ignored(self):
        event("assigned", "u1", "HOD", at(0))
        event("assigned", "u1", "HOD", at(1))
        event("removed", "u1", "HOD", at(2))
        [p] = self.results()
        self.assertEqual(p["assigned_at"], at(0).isoformat())

    def test_reassigned_after_removal_makes_two_periods(self):
        event("assigned", "u1", "HOD", at(0))
        event("removed", "u1", "HOD", at(1))
        event("assigned", "u1", "HOD", at(5))
        rows = self.results()
        self.assertEqual([r["assigned_at"] for r in rows], [at(5).isoformat(), at(0).isoformat()])

    def test_initial_load_row_is_inexact_and_labelled(self):
        event("assigned", "u1", "HOD", at(0), app="initial load", actor=None, note="initial load",
              recorded=at(30))
        [p] = self.results()
        self.assertEqual((p["assigned_by"], p["assigned_exact"]), ("Held when tracking started", False))
        self.assertEqual(svc.periods()["tracking_started"], at(30).isoformat())

    def test_acting_shown_when_working_differs(self):
        event("assigned", "u1", "HOD", at(0), working="u2")
        self.assertEqual(self.results()[0]["acting"], "u2")

    def test_source_labels(self):
        def label(app, actor, note="", db_user="postgres"):
            return svc.source_label(RoleHistory(app=app, actor=actor, note=note, db_user=db_user))
        self.assertEqual(label("fusion_sysadmin", "op"), "System Admin: op")
        self.assertEqual(label("fusion_sysadmin", None), "System Admin")
        self.assertEqual(label("", None), "Fusion app")
        self.assertEqual(label("psql", None), "Database: psql (postgres)")
        self.assertEqual(label("database restore", "op"), "Database restore: op")
        self.assertEqual(label("initial load", None, note="initial load"), "Held when tracking started")
        self.assertEqual(label("role history repair", "command: role_history_repair"), "Role history repair")

    def test_format_duration(self):
        def d(**kw):
            return svc.format_duration(T0, T0 + datetime.timedelta(**kw))
        self.assertEqual(d(minutes=30), "< 1 h")
        self.assertEqual(d(hours=5), "5 h")
        self.assertEqual(d(days=1), "1 day")
        self.assertEqual(d(days=12), "12 days")
        self.assertEqual(d(days=70), "2 mo")
        self.assertEqual(d(days=362), "11 mo")
        self.assertEqual(d(days=365 + 92), "1 yr 3 mo")
        self.assertEqual(d(days=730), "2 yr")
        self.assertEqual(svc.format_duration(None, T0), "")

    def test_filters_person_role_state_dates_students(self):
        factory = ErpFactory(seed=41)
        person = factory.employee(kind="faculty", department="CSE")
        event("assigned", person.username, "HOD", at(0), user_id=person.id)
        event("removed", person.username, "HOD", at(10), user_id=person.id)
        event("assigned", "u2", "Dean", at(20))
        event("assigned", "21BCS001", "student", at(0))

        def names(**kw):
            return sorted((r["username"], r["role"]) for r in self.results(**kw))

        self.assertEqual(names(), sorted([(person.username, "HOD"), ("u2", "Dean")]))
        self.assertIn(("21BCS001", "student"), names(include_students=True))
        self.assertEqual(names(person=person.last_name.upper()), [(person.username, "HOD")])
        self.assertEqual(names(role="Dean"), [("u2", "Dean")])
        self.assertEqual(names(state="holding"), [("u2", "Dean")])
        self.assertEqual(names(state="removed"), [(person.username, "HOD")])
        # HOD ran 10 Jan 09:00 to 20 Jan 09:00; Dean from 20 Jan 09:00, still held.
        self.assertEqual(names(date_from=datetime.date(2026, 1, 21), date_to=datetime.date(2026, 1, 31)),
                         [("u2", "Dean")])
        self.assertEqual(names(date_from=datetime.date(2026, 1, 1), date_to=datetime.date(2026, 1, 12)),
                         [(person.username, "HOD")])
        rows = self.results()
        self.assertEqual(next(r for r in rows if r["role"] == "HOD")["full_name"],
                         f"{person.first_name} {person.last_name}")

    def test_date_filter_uses_indian_days(self):
        """Removed 13-01-2026 03:00 IST (12-01 21:30 UTC): the page shows 13-01,
        so a From of 13-01-2026 must include it."""
        removed_at = timezone.make_aware(datetime.datetime(2026, 1, 12, 21, 30), datetime.timezone.utc)
        event("assigned", "u1", "HOD", at(-5))
        event("removed", "u1", "HOD", removed_at)
        rows = self.results(date_from=datetime.date(2026, 1, 13), date_to=datetime.date(2026, 1, 13))
        self.assertEqual([r["role"] for r in rows], ["HOD"])

    def test_roles_list_and_tracking_active_on_sqlite(self):
        event("assigned", "u1", "HOD", at(0))
        event("assigned", "21BCS001", "student", at(0))
        result = svc.periods()
        self.assertEqual(result["roles"], ["HOD"])          # student hidden with the switch off
        self.assertEqual(svc.periods(include_students=True)["roles"], ["HOD", "student"])
        self.assertIsNone(result["tracking_active"])
        self.assertIsNone(svc.tracking_active())


class RoleHistoryApiTests(APITestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        self.client.force_authenticate(User.objects.create_user(username="viewer", password="x", is_staff=True))

    def test_api_returns_periods_and_rejects_bad_date(self):
        event("assigned", "u1", "HOD", at(0))
        response = self.client.get(reverse("role-history-list"), {"role": "HOD", "state": "all"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 1)
        response = self.client.get(reverse("role-history-list"), {"from": "31-12-2026"})
        self.assertEqual(response.status_code, 400)
        self.assertIs(response.json()["success"], False)
        response = self.client.get(reverse("role-history-list"), {"state": "maybe"})
        self.assertEqual(response.status_code, 400)

    def test_anonymous_cannot_read(self):
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(reverse("role-history-list")).status_code, (401, 403))

    def test_non_staff_operator_is_refused(self):
        self.client.force_authenticate(User.objects.create_user(username="plain", password="x"))
        self.assertEqual(self.client.get(reverse("role-history-list")).status_code, 403)

    def test_before_install_the_page_says_tracking_is_not_active(self):
        from django.db import connection
        with connection.cursor() as c:
            c.execute("DROP TABLE sysadmin_role_history")
        response = self.client.get(reverse("role-history-list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["count"], response.json()["tracking_active"]), (0, False))
