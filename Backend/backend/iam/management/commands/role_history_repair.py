"""Reinstall role tracking, merge any history saved by an unfinished restore, and
write the rows that bring history back in line.

Use after anything that may have changed roles while tracking was off: a
restore done outside the System Admin, a dropped trigger, a manual pg_restore.
"""
from django.core.management.base import BaseCommand

from api.services import role_history


class Command(BaseCommand):
    help = "Reinstall the role-history trigger and reconcile history with the roles held now"

    def handle(self, *args, **opts):
        result = role_history.repair()
        self.stdout.write(self.style.SUCCESS(
            f"Role tracking installed. Saved history merged: {result['merged']} row(s). "
            f"Reconciled: {result['reconciled_removed']} removed, {result['reconciled_assigned']} assigned."))
