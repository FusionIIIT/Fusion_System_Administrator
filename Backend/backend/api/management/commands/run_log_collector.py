"""Collect Fusion's and the System Admin's logs for the Logs page.

Reads journald and nginx's JSON access log every few seconds into system_db
(see api/logs/collector.py). A lock file makes sure only one copy runs.

    python manage.py run_log_collector          # run (blocks)
    python manage.py run_log_collector --once   # one round, then exit
"""
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, connections

from api.logs import collector as collector_module
from api.scheduler import acquire_single_runner_lock
from api.views.backups import BACKUP_DIR

DEFAULT_LOCK_FILE = str(BACKUP_DIR / ".log-collector.lock")


class Command(BaseCommand):
    help = "Collect logs into system_db for the Logs page (one process only)."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run one round and exit.")
        parser.add_argument("--interval", type=float, default=5.0, help="Seconds between rounds.")
        parser.add_argument("--lock-file", default=DEFAULT_LOCK_FILE)

    def handle(self, *args, **options):
        lock = acquire_single_runner_lock(options["lock_file"])
        if lock is None:
            raise CommandError(f"Another log collector holds {options['lock_file']}; not starting a second one.")
        try:
            collector = collector_module.Collector(
                sources=collector_module.build_sources(),
                unit_runner=collector_module.default_unit_runner,
            )
            while True:
                close_old_connections()
                try:
                    collector.run_once()
                except Exception:
                    collector_module.logger.exception("Log collector round failed")
                    connections.close_all()  # a dropped database connection reopens next round
                if options["once"]:
                    break
                time.sleep(max(0.5, options["interval"]))
        finally:
            lock.close()
