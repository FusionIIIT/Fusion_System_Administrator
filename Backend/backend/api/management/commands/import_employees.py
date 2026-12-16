"""Bring faculty and staff in line with the institute's employee list (CSV).

    python manage.py import_employees employees.csv            # dry run: report only
    python manage.py import_employees employees.csv --apply    # write

CSV columns: kind, pf_no, title, name, designation, department, gender, email,
phone, status, source. No email is sent to anyone.
"""
import csv

from django.core.management.base import BaseCommand, CommandError

from ...services import employee_import

REQUIRED = {"kind", "pf_no", "title", "name", "designation", "department", "gender", "email", "phone",
            "status"}


class Command(BaseCommand):
    help = "Update and register faculty and staff from the institute employee list (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("csv_path")
        parser.add_argument("--apply", action="store_true", help="Write the changes (default: report only).")
        parser.add_argument("--by", default="import_employees", help="Name recorded as the operator.")
        parser.add_argument("--accept-name-matches", action="store_true",
                            help="Also apply rows matched by name only (check them in the dry run first).")

    def handle(self, *args, **options):
        try:
            with open(options["csv_path"], newline="", encoding="utf-8-sig") as handle:
                reader = csv.DictReader(handle)
                missing = REQUIRED - set(reader.fieldnames or [])
                if missing:
                    raise CommandError(f"CSV is missing columns: {', '.join(sorted(missing))}")
                rows = [{key: (value or "") for key, value in row.items()} for row in reader]
        except OSError as exc:
            raise CommandError(str(exc))
        result = employee_import.run(rows, apply=options["apply"], operator=options["by"],
                                     accept_name_matches=options["accept_name_matches"])
        self.stdout.write(result["report"])
