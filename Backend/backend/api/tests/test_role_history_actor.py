"""The System Admin's own role changes carry the operator (Postgres only).
All data is synthetic."""
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection
from django.test import tag
from django.urls import reverse
from rest_framework.test import APITestCase

from iam.models import IamUser
from iam.tests.erp_fixture import ErpFactory

from ..models.erp import RoleHistory
from ..services.role_history import acting_as, install


@tag("postgres")
class RoleHistoryActorTests(APITestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        with connection.cursor() as c:
            c.execute("DROP TABLE IF EXISTS sysadmin_role_history")
        install()
        self.factory = ErpFactory(seed=31)
        self.user = self.factory.employee(kind="faculty", department="CSE")
        self.factory.designation("HOD")
        self.factory.designation("Dean")

    def history(self):
        return list(RoleHistory.objects.filter(username=self.user.username).order_by("id"))

    def test_connection_identifies_as_system_admin(self):
        with connection.cursor() as c:
            c.execute("SELECT current_setting('application_name')")
            self.assertEqual(c.fetchone()[0], "fusion_sysadmin")

    def test_assign_roles_api_records_operator(self):
        operator = User.objects.create_user(username="operator", password="x", is_staff=True)
        self.client.force_authenticate(user=operator)
        url = reverse("update_user_roles")
        response = self.client.put(url, {"username": self.user.username, "roles": ["HOD"]}, format="json")
        self.assertEqual(response.status_code, 200)
        response = self.client.put(url, {"username": self.user.username, "roles": ["Dean"]}, format="json")
        self.assertEqual(response.status_code, 200)
        rows = self.history()
        self.assertEqual((rows[0].action, rows[0].designation, rows[0].actor, rows[0].app),
                         ("assigned", "HOD", "operator", "fusion_sysadmin"))
        self.assertEqual([(r.action, r.designation, r.actor) for r in rows[1:]],
                         [("removed", "HOD", "operator"), ("assigned", "Dean", "operator")])

    def test_actor_does_not_leak_after_transaction(self):
        with acting_as("op1"):
            self.factory.holds(self.user, "HOD")
        other = self.factory.employee(kind="staff", department="CSE")
        self.factory.holds(other, "Registrar")
        later = RoleHistory.objects.get(username=other.username)
        self.assertIsNone(later.actor)
        self.assertEqual(self.history()[0].actor, "op1")

    def test_assign_role_command_records_command_actor(self):
        IamUser.objects.create(erp_user_id=self.user.id, username=self.user.username, kind="faculty")
        call_command("assign_role", "--user", self.user.username, "--designation", "HOD", stdout=StringIO())
        self.assertEqual(self.history()[0].actor, "command: assign_role")

    def test_actor_is_restored_when_a_nested_block_fails(self):
        with acting_as("outer"):
            try:
                with acting_as("inner"):
                    raise RuntimeError("boom")
            except RuntimeError:
                pass
            self.factory.holds(self.user, "HOD")
        self.assertEqual(self.history()[0].actor, "outer")
