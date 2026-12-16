"""Check the data-change audit: the hash chain, the daily seals, and a seal from an email.

    python manage.py audit_verify --full
    python manage.py audit_verify --day 15-12-2026 --hash <chain hash from that day's seal email>

The email is kept off this server, so it still proves the rows when someone with
database access has rewritten both the rows and the seal table. Exits 1 on any mismatch.
"""
import datetime
import sys

from django.core.management.base import BaseCommand, CommandError

from api.logs import audit_source
from api.models import AuditChange


class Command(BaseCommand):
    help = "Verify the audit hash chain, the daily seals, and optionally a seal hash from an email"

    def add_arguments(self, parser):
        parser.add_argument("--full", action="store_true", help="recheck every row, not a sample")
        parser.add_argument("--day", help="DD-MM-YYYY (IST) of a seal email to compare")
        parser.add_argument("--hash", help="the chain hash printed in that day's seal email")

    def handle(self, *args, **opts):
        if bool(opts["day"]) != bool(opts["hash"]):
            raise CommandError("Give --day and --hash together.")
        failed = False
        if opts["full"] or not opts["day"]:
            bad = audit_source.verify_chain(since_id=None if opts["full"] else self._latest_minus(1000))
            if bad is None:
                self.stdout.write(self.style.SUCCESS("Chain: every checked row matches."))
            else:
                failed = True
                self.stderr.write(f"Chain: row {bad} does not match (changed or removed rows).")
            seal = audit_source.check_seals()
            if seal is None:
                self.stdout.write(self.style.SUCCESS("Seals: every kept day matches its seal."))
            else:
                failed = True
                self.stderr.write(f"Seals: rows for {seal} no longer match that day's seal.")
        if opts["day"]:
            try:
                day = datetime.datetime.strptime(opts["day"], "%d-%m-%Y").date()
            except ValueError:
                raise CommandError("Day must be DD-MM-YYYY.")
            start, end = audit_source._ist_day_bounds(day)
            last = (AuditChange.objects.filter(at__gte=start, at__lt=end).order_by("id")
                    .values_list("id", "hash").last())
            if last is None:
                failed = True
                self.stderr.write(f"No audit rows kept for {opts['day']} (archived to the NAS, or none).")
            elif last[1] == opts["hash"].strip().lower():
                self.stdout.write(self.style.SUCCESS(
                    f"{opts['day']}: the kept rows match the emailed seal (last row {last[0]})."))
            else:
                failed = True
                self.stderr.write(f"{opts['day']}: MISMATCH. The last row ({last[0]}) has hash {last[1]}, "
                                  "the email says otherwise: rows were changed after the seal.")
        if failed:
            sys.exit(1)

    @staticmethod
    def _latest_minus(n):
        latest = AuditChange.objects.order_by("-id").values_list("id", flat=True).first()
        return max(0, latest - n) if latest else None
