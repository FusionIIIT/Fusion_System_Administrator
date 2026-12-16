"""Install the data-change audit and attach it to every ERP table that lacks it.

Run after every Fusion migrate. Needs the database user that owns the ERP tables.
"""
from django.core.management.base import BaseCommand

from api.services import audit


class Command(BaseCommand):
    help = "Install the data-change audit trigger on every ERP table that lacks it"

    def handle(self, *args, **opts):
        audit.install()
        newly = audit.attach_all()
        missing = audit.uncovered()
        self.stdout.write(self.style.SUCCESS(
            f"Audit installed. Newly covered: {len(newly)} table(s). "
            f"Not covered: {', '.join(missing) if missing else 'none'}."))
