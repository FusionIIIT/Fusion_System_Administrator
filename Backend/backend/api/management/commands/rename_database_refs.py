"""Point backup history at a database's new name after it was renamed.

Every backup, restore, schedule and health-check row stores the name of the
database it belongs to. After ALTER DATABASE ... RENAME and the .env change,
those rows still carry the old name: the Backups page splits the history in
two, and a schedule whose name is no longer configured is skipped, so the
nightly backup would stop without an error.

    python manage.py rename_database_refs --from fusion_newui_prod --to fusion_prod_academic
    python manage.py rename_database_refs --from fusion_newui_prod --to fusion_prod_academic --apply

Without --apply it only reports. Dump files stay where they are: each backup
row keeps its own file path. Running it again changes nothing.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.models import BackupRecord, BackupSchedule, HealthCheck, RestoreRecord
from api.views import backups

MODELS = (BackupRecord, RestoreRecord, BackupSchedule, HealthCheck)


class Command(BaseCommand):
    help = "Rename a database in the backup history after the database itself was renamed."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="old", required=True, help="Old database name")
        parser.add_argument("--to", dest="new", required=True, help="New database name")
        parser.add_argument("--apply", action="store_true", help="Make the change (default: report only)")

    def handle(self, *args, old, new, apply, **options):
        if backups._alias_for_db_name(new) is None:
            raise CommandError(
                f"{new!r} is not a configured database. Rename the database and set "
                "DB_NAME / SYSTEM_DB_NAME in .env first, then run this again."
            )
        if old == new:
            raise CommandError("--from and --to are the same.")
        if (BackupSchedule.objects.filter(db_name=new).exists()
                and BackupSchedule.objects.filter(db_name=old).exists()):
            raise CommandError(
                f"{new!r} already has a backup schedule, and so does {old!r}. "
                "Delete one of them on the Backups page, then run this again."
            )

        counts = {model.__name__: model.objects.filter(db_name=old).count() for model in MODELS}
        total = sum(counts.values())
        for name, count in counts.items():
            self.stdout.write(f"  {name}: {count}")

        if not apply:
            self.stdout.write(f"Dry run: {total} row(s) would move from {old} to {new}. "
                              "Add --apply to make the change.")
            return

        with transaction.atomic(using="system_db"):
            for model in MODELS:
                model.objects.filter(db_name=old).update(db_name=new)
        self.stdout.write(self.style.SUCCESS(f"Done: {total} row(s) moved from {old} to {new}."))
