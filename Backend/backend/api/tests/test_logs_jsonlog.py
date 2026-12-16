"""The System Admin writes one JSON object per log line, masked, and never fails a request."""
import json
import logging

from django.contrib.auth.models import User
from django.test import RequestFactory, SimpleTestCase, TestCase

from api.logs.jsonlog import JsonFormatter


def _record(msg="boom", args=(), level=logging.ERROR, exc_info=None, **extra):
    record = logging.LogRecord("api.test", level, __file__, 1, msg, args, exc_info)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


class JsonFormatterTests(SimpleTestCase):
    def setUp(self):
        self.fmt = JsonFormatter(app="sysadmin")

    def test_formatter_basic_fields(self):
        request = RequestFactory().get("/x/?token=s", HTTP_X_REQUEST_ID="r1", HTTP_X_REAL_IP="1.2.3.4")
        out = json.loads(self.fmt.format(_record(request=request, status_code=500)))
        self.assertEqual(out["app"], "sysadmin")
        self.assertEqual(out["level"], "error")
        self.assertEqual(out["logger"], "api.test")
        self.assertEqual(out["message"], "boom")
        self.assertEqual(out["method"], "GET")
        self.assertEqual(out["path"], "/x/?token=***")
        self.assertEqual(out["request_id"], "r1")
        self.assertEqual(out["ip"], "1.2.3.4")
        self.assertEqual(out["status"], 500)
        self.assertEqual(out["user"], "")
        self.assertTrue(out["ts"].endswith("Z") or "+00:00" in out["ts"])
        self.assertEqual(len(self.fmt.format(_record()).splitlines()), 1)

    def test_forwarded_for_used_when_no_real_ip(self):
        request = RequestFactory().get("/x/", HTTP_X_FORWARDED_FOR="5.6.7.8, 10.0.0.1")
        self.assertEqual(json.loads(self.fmt.format(_record(request=request)))["ip"], "5.6.7.8")

    def test_formatter_exception_fields_masked(self):
        try:
            raise ValueError("password=hunter2")
        except ValueError:
            import sys
            record = _record(exc_info=sys.exc_info())
        out = json.loads(self.fmt.format(record))
        self.assertEqual(out["exc_type"], "ValueError")
        self.assertNotIn("hunter2", out["exc_message"])
        self.assertNotIn("hunter2", out["traceback"])
        self.assertIn("Traceback", out["traceback"])

    def test_formatter_never_raises(self):
        broken = _record(msg="%d items", args=("not-a-number",))
        out = self.fmt.format(broken)
        self.assertIsInstance(out, str)
        self.assertTrue(out.startswith("jsonlog-fallback"))

    def test_username_extra_is_kept(self):
        out = json.loads(self.fmt.format(_record(username="op1")))
        self.assertEqual(out["username"], "op1")


class ConsoleLoginLoggingTests(TestCase):
    databases = {"default", "system_db"}

    def test_console_login_logs_failure_without_password(self):
        with self.assertLogs("backend.auth", "WARNING") as logs:
            response = self.client.post("/api/login/", {"username": "nobody", "password": "Wr0ngPass!"})
        self.assertEqual(response.status_code, 400)
        record = logs.records[0]
        self.assertEqual(record.getMessage(), "console login failed")
        self.assertEqual(record.username, "nobody")
        formatted = JsonFormatter(app="sysadmin").format(record)
        self.assertNotIn("Wr0ngPass!", formatted)
        self.assertEqual(json.loads(formatted)["username"], "nobody")

    def test_console_login_logs_success(self):
        User.objects.db_manager("system_db").create_user("op1", password="Right-Pass-1")
        with self.assertLogs("backend.auth", "INFO") as logs:
            response = self.client.post("/api/login/", {"username": "op1", "password": "Right-Pass-1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(logs.records[0].getMessage(), "console login ok")
        self.assertEqual(logs.records[0].username, "op1")
        self.assertEqual(logs.records[0].levelno, logging.INFO)


class RequestContextTests(SimpleTestCase):
    """A log call without `request=` inside a request still gets that request's fields."""

    def test_records_inside_a_request_get_its_fields(self):
        from django.conf import settings
        from api.logs.jsonlog import RequestContextMiddleware

        self.assertIn("api.logs.jsonlog.RequestContextMiddleware", settings.MIDDLEWARE)
        fmt = JsonFormatter(app="sysadmin")
        seen = {}

        def view(request):
            seen["inside"] = json.loads(fmt.format(_record()))
            return "response"

        request = RequestFactory().post("/api/backups/?token=s", HTTP_X_REQUEST_ID="rq-9")
        self.assertEqual(RequestContextMiddleware(view)(request), "response")
        self.assertEqual(seen["inside"]["path"], "/api/backups/?token=***")
        self.assertEqual(seen["inside"]["request_id"], "rq-9")
        self.assertNotIn("path", json.loads(fmt.format(_record())))  # cleared afterwards
