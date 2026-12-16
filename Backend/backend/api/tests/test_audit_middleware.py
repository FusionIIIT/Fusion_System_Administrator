"""The System Admin tags its own ERP writes with the operator, and logs them.

All data is synthetic.
"""
import logging

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import tag
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from iam.tests.erp_fixture import ErpFactory

from ..models.erp import RoleHistory
from ..services.role_history import install as install_role_history


class AuditMiddlewareTests(APITestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        self.operator = User.objects.create_user(username="operator", password="x", is_staff=True)
        token = Token.objects.create(user=self.operator)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        self.factory = ErpFactory(seed=41)
        self.faculty = self.factory.employee(kind="faculty", department="CSE")
        # The login tests below count against the per-address login rate limit, which
        # lives in the cache across tests; leave it empty for whatever runs next.
        self.addCleanup(cache.clear)

    def test_write_logs_action_line_with_operator(self):
        with self.assertLogs("api.audit", "INFO") as logs:
            self.client.post(reverse("faculty-status-set"),
                             {"username": self.faculty.username, "status": "on_lien",
                              "effective_from": "2026-12-01"}, format="json")
        [record] = logs.records
        self.assertEqual((record.action, record.username, record.role, record.role_verified),
                         ("write", "operator", "System Admin", True))
        self.assertIsInstance(record.status_code, int)

    def test_reads_and_anonymous_writes_log_nothing(self):
        with self.assertLogs("api.audit", "INFO") as logs:
            logging.getLogger("api.audit").info("marker")
            self.client.get(reverse("faculty-status-list"))
            self.client.credentials()
            self.client.post(reverse("api-login"), {"username": "nobody", "password": "x"}, format="json")
        self.assertEqual([r.getMessage() for r in logs.records], ["marker"])

    def test_login_and_logout_with_an_old_cookie_are_not_writes(self):
        with self.assertLogs("api.audit", "INFO") as logs:
            logging.getLogger("api.audit").info("marker")
            # The operator's token is still sent (an old cookie) while a failed login is tried.
            self.client.post(reverse("api-login"), {"username": "nobody", "password": "x"}, format="json")
            self.client.post(reverse("api-logout"))
        self.assertEqual([r.getMessage() for r in logs.records], ["marker"])

    def test_login_lines_carry_action(self):
        self.client.credentials()
        with self.assertLogs("backend.auth", "INFO") as logs:
            self.client.post(reverse("api-login"), {"username": "operator", "password": "x"}, format="json")
            self.client.post(reverse("api-login"), {"username": "operator", "password": "wrong"}, format="json")
        self.assertEqual([r.action for r in logs.records], ["login", "login_failed"])


@tag("postgres")
class AuditMiddlewarePostgresTests(AuditMiddlewareTests):
    def _settings(self):
        with connection.cursor() as c:
            c.execute("SELECT current_setting('fusion.actor', true), current_setting('fusion.role', true), "
                      "current_setting('fusion.role_verified', true)")
            return c.fetchone()

    def test_role_change_records_operator_and_settings_cleared(self):
        with connection.cursor() as c:
            c.execute("DROP TABLE IF EXISTS sysadmin_role_history")
        install_role_history()
        self.factory.designation("HOD")
        response = self.client.put(reverse("update_user_roles"),
                                   {"username": self.faculty.username, "roles": ["HOD"]}, format="json")
        self.assertEqual(response.status_code, 200)
        row = RoleHistory.objects.get(username=self.faculty.username)
        self.assertEqual(row.actor, "operator")
        self.assertFalse(any(self._settings()))
