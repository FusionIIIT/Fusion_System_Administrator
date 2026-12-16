"""Run the scheduled backups set on the Backups page.

This is the only process that runs them (systemd: fusion-backup-scheduler).
The web app stores schedules; this reloads them every minute, so a schedule
saved, edited, paused or deleted on the page takes effect within a minute.
A lock file makes sure only one copy runs.

    python manage.py run_backup_scheduler          # run (blocks)
    python manage.py run_backup_scheduler --list   # show schedules and next runs
"""
import logging
import signal

from apscheduler.schedulers.blocking import BlockingScheduler
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from api import scheduler as backup_scheduler
from api.models import BackupSchedule
from api.views.backups import BACKUP_DIR

DEFAULT_LOCK_FILE = str(BACKUP_DIR / ".backup-scheduler.lock")


class Command(BaseCommand):
    help = "Run the scheduled backups (one process only; times are IST)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--list",
            action="store_true",
            help="Print the schedules and their next run, then exit.",
        )
        parser.add_argument(
            "--lock-file",
            default=DEFAULT_LOCK_FILE,
            help="Lock that keeps a second copy from running (default: %(default)s).",
        )

    def handle(self, *args, **options):
        if options["list"]:
            self._list()
            return

        lock = backup_scheduler.acquire_single_runner_lock(options["lock_file"])
        if lock is None:
            raise CommandError(
                f"Another backup scheduler holds {options['lock_file']}; not starting a second one."
            )

        # The journal is where this service's runs are read, so log to stderr.
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )

        sched = BlockingScheduler(timezone=backup_scheduler.SCHEDULE_TZ)
        backup_scheduler.sync_jobs(sched)
        # Faculty status changes dated today or earlier: catch up now (the
        # server may have been down at midnight), then daily at 00:05 IST.
        backup_scheduler.run_faculty_status_job()
        backup_scheduler.register_faculty_status_job(sched)
        sched.add_job(
            backup_scheduler.sync_jobs,
            "interval",
            seconds=backup_scheduler.SYNC_INTERVAL_SECONDS,
            args=[sched],
            id="sync_schedules",
            coalesce=True,
            max_instances=1,
        )

        def stop(signum, frame):
            sched.shutdown(wait=False)

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)

        logging.getLogger(__name__).info(
            "Backup scheduler started (times are %s).", backup_scheduler.SCHEDULE_TZ_LABEL
        )
        try:
            sched.start()
        finally:
            lock.close()

    def _list(self):
        schedules = list(BackupSchedule.objects.order_by("db_name"))
        if not schedules:
            self.stdout.write("No backup schedules.")
            return
        from api.views.backups import _alias_for_db_name

        now = timezone.now()
        for s in schedules:
            state = "enabled" if s.enabled else "paused"
            if _alias_for_db_name(s.db_name) is None:
                state += ", SKIPPED: not a configured database"
            try:
                nxt = backup_scheduler.next_run_time(s, now)
                nxt = timezone.localtime(nxt, timezone=_ist()).strftime("%Y-%m-%d %H:%M IST") if nxt else "-"
            except ValueError as exc:
                nxt = f"invalid: {exc}"
            last = (
                timezone.localtime(s.last_run_at, timezone=_ist()).strftime("%Y-%m-%d %H:%M IST")
                if s.last_run_at else "never"
            )
            self.stdout.write(
                f"{backup_scheduler.describe(s)} [{state}] next: {nxt}  last: {last}"
            )


def _ist():
    import datetime

    return datetime.timezone(datetime.timedelta(hours=5, minutes=30), "IST")
