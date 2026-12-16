"""On PostgreSQL: the real p95, and the page stays fast at a full 30 days of data."""
import datetime
import random
import time

from django.contrib.auth.models import User
from django.test import TransactionTestCase, tag
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ..models import LogEvent, RequestLog

DB = "system_db"


@tag("postgres")
class LogsPostgresTests(TransactionTestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(User.objects.db_manager(DB).create_user("op1", password="x", is_staff=True))
        self.now = timezone.now()

    def window(self, days):
        return {"from": (self.now - datetime.timedelta(days=days)).isoformat(),
                "to": (self.now + datetime.timedelta(minutes=1)).isoformat()}

    def test_p95_uses_percentile_cont(self):
        rows = [RequestLog(ts=self.now - datetime.timedelta(minutes=1), app="fusion", path_pattern="/api/p/",
                           status=200, request_time_ms=ms, line_key=f"p{ms}") for ms in range(1, 101)]
        RequestLog.objects.bulk_create(rows)
        data = self.client.get(reverse("logs-requests"), self.window(1)).json()
        self.assertEqual(data["summary"]["slowest"][0], {"path_pattern": "/api/p/", "p95_ms": 95, "count": 100})

    def test_p95_and_timing(self):
        rng = random.Random(7)
        patterns = [f"/api/module{i}/:id/" for i in range(60)]
        start = self.now - datetime.timedelta(days=30)
        batch = []
        rows = 1500000  # the spec's ~50k requests a day, for the full 30 days kept
        for i in range(rows):
            batch.append(RequestLog(
                ts=start + datetime.timedelta(seconds=i * 30 * 86400 / rows), app=rng.choice(("fusion", "fusion", "sysadmin")),
                method="GET", path_pattern=rng.choice(patterns), path="/api/x/",
                status=rng.choice((200,) * 20 + (404, 500)), request_time_ms=rng.randint(5, 4000),
                ip=f"10.0.{rng.randint(0, 40)}.{rng.randint(1, 250)}", line_key=f"t{i}"))
            if len(batch) == 20000:
                RequestLog.objects.bulk_create(batch)
                batch = []
        LogEvent.objects.bulk_create([
            LogEvent(ts=start + datetime.timedelta(minutes=i * 8), app="fusion", level="error", kind="log",
                     logger="django.request", message="x", source_cursor=f"e{i}") for i in range(5000)])
        from django.db import connections
        with connections["system_db"].cursor() as cursor:
            cursor.execute("ANALYZE logs_request")  # autovacuum does this on the server
        checks = [(name, {}) for name in ("logs-overview", "logs-requests", "logs-security")]
        checks += [("logs-requests", {"page": 5}), ("logs-requests", {"status": "5xx"}),
                   ("logs-requests", {"path_pattern": "/api/module7/:id/"})]
        for name, extra in checks:
            began = time.monotonic()
            response = self.client.get(reverse(name), {**self.window(30), **extra})
            took = time.monotonic() - began
            with self.subTest(name=name, extra=extra):
                self.assertEqual(response.status_code, 200)
                self.assertLess(took, 2.0, f"{name} took {took:.2f}s")
        self.assertEqual(self.client.get(reverse("logs-overview"), self.window(30)).json()["kpis"]["requests"]["value"],
                         rows)
