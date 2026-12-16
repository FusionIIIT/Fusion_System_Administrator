"""Renaming the prod databases (fusion_newui_prod -> fusion_prod_academic,
fusion_system_db -> fusion_prod_sysadmin) must not break backups.

Two things tied backups to the old names: the restore check listed the ERP
database by name, and every backup, restore, schedule and health-check row
stores the database name it belongs to (a schedule whose name is no longer
configured is skipped, so the nightly backup would stop silently).
"""
import io
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from ..models import BackupRecord, BackupSchedule, HealthCheck, RestoreRecord
from ..views import backups

NAMES = {"default": "fusion_prod_academic", "system_db": "fusion_prod_sysadmin"}


def renamed_settings(test):
    """Act as if .env already names the renamed databases."""
    for target, side_effect in (
        ("api.views.backups._db_name_for_alias", lambda alias: NAMES[alias]),
        ("api.views.backups._alias_for_db_name",
         lambda name: {v: k for k, v in NAMES.items()}.get(name)),
    ):
        patcher = mock.patch(target, side_effect=side_effect)
        patcher.start()
        test.addCleanup(patcher.stop)


class RestorableTests(TestCase):
    def setUp(self):
        renamed_settings(self)

    def test_configured_erp_database_is_restorable_whatever_its_name(self):
        self.assertTrue(backups._is_restorable("fusion_prod_academic"))

    def test_system_database_is_never_restorable(self):
        self.assertFalse(backups._is_restorable("fusion_prod_sysadmin"))

    def test_unknown_database_is_not_restorable(self):
        self.assertFalse(backups._is_restorable("someone_elses_db"))


class RenameDatabaseRefsTests(TestCase):
    databases = {"default", "system_db"}

    def setUp(self):
        renamed_settings(self)
        self.backup = BackupRecord.objects.create(
            db_name="fusion_newui_prod", status="success",
            file_path="/srv/backups/fusion_newui_prod/fusion_newui_prod__x.dump")
        RestoreRecord.objects.create(db_name="fusion_newui_prod", status="success")
        BackupSchedule.objects.create(db_name="fusion_newui_prod")
        HealthCheck.objects.create(db_name="fusion_newui_prod")
        BackupRecord.objects.create(db_name="fusion_system_db", status="success")

    def run_command(self, *args):
        out = io.StringIO()
        call_command("rename_database_refs", *args, stdout=out)
        return out.getvalue()

    def names(self, model):
        return sorted(model.objects.values_list("db_name", flat=True))

    def test_dry_run_reports_and_changes_nothing(self):
        out = self.run_command("--from", "fusion_newui_prod", "--to", "fusion_prod_academic")

        self.assertIn("4 row(s)", out)
        self.assertIn("Dry run", out)
        self.assertEqual(self.names(BackupSchedule), ["fusion_newui_prod"])

    def test_apply_moves_every_row_and_keeps_file_paths(self):
        self.run_command("--from", "fusion_newui_prod", "--to", "fusion_prod_academic", "--apply")

        self.assertEqual(self.names(BackupRecord), ["fusion_prod_academic", "fusion_system_db"])
        self.assertEqual(self.names(RestoreRecord), ["fusion_prod_academic"])
        self.assertEqual(self.names(BackupSchedule), ["fusion_prod_academic"])
        self.assertEqual(self.names(HealthCheck), ["fusion_prod_academic"])
        self.backup.refresh_from_db()
        self.assertEqual(self.backup.file_path,
                         "/srv/backups/fusion_newui_prod/fusion_newui_prod__x.dump")

    def test_refuses_a_name_that_is_not_configured_yet(self):
        with self.assertRaisesMessage(CommandError, "not a configured database"):
            self.run_command("--from", "fusion_newui_prod", "--to", "fusion_prod_academc", "--apply")
        self.assertEqual(self.names(BackupSchedule), ["fusion_newui_prod"])

    def test_refuses_when_the_new_name_already_has_a_schedule(self):
        BackupSchedule.objects.create(db_name="fusion_prod_academic")

        with self.assertRaisesMessage(CommandError, "already has a backup schedule"):
            self.run_command("--from", "fusion_newui_prod", "--to", "fusion_prod_academic", "--apply")
        self.assertEqual(self.names(BackupRecord), ["fusion_newui_prod", "fusion_system_db"])

    def test_running_twice_is_harmless(self):
        self.run_command("--from", "fusion_newui_prod", "--to", "fusion_prod_academic", "--apply")
        out = self.run_command("--from", "fusion_newui_prod", "--to", "fusion_prod_academic", "--apply")

        self.assertIn("0 row(s)", out)
