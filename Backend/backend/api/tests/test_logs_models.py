"""The log tables live in system_db, next to the backup bookkeeping."""
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from backend.routers import SystemDBRouter

from ..models import CollectorState, HealthSnapshot, LogEvent, LogIssue, RequestLog


class LogModelTests(TestCase):
    databases = {"default", "system_db"}

    def test_models_route_to_system_db(self):
        router = SystemDBRouter()
        for model in (LogEvent, RequestLog, LogIssue, HealthSnapshot, CollectorState):
            with self.subTest(model=model.__name__):
                self.assertEqual(router.db_for_write(model), "system_db")
                self.assertEqual(router.db_for_read(model), "system_db")

    def test_source_cursor_unique(self):
        LogEvent.objects.create(ts=timezone.now(), app="fusion", level="error", source_cursor="c1")
        with self.assertRaises(IntegrityError), transaction.atomic(using="system_db"):
            LogEvent.objects.create(ts=timezone.now(), app="fusion", level="error", source_cursor="c1")
