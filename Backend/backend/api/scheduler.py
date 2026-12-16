"""Scheduled backups.

The web app does not run a scheduler. It stores BackupSchedule rows and their
next run time (`refresh_next_run`). The schedules are run by one dedicated
process, `manage.py run_backup_scheduler` (systemd: fusion-backup-scheduler),
which reloads them from the database every minute (`sync_jobs`).

Starting a scheduler inside the web app ran it in every gunicorn worker, so a
schedule would fire once per worker; and the start-up check looked for the
backup tables in the ERP database rather than system_db, so in production it
never started at all.

Schedule times (hour/minute, weekday, day of month, custom cron) are IST.
"""
import datetime
import fcntl
import logging
import time

from apscheduler.triggers.cron import CronTrigger
from django.db import close_old_connections
from django.utils import timezone

logger = logging.getLogger(__name__)

SCHEDULE_TZ = "Asia/Kolkata"
SCHEDULE_TZ_LABEL = "IST"
SYNC_INTERVAL_SECONDS = 60
# A pg_dump of the ERP is large; more often than this would fill the disk.
MIN_INTERVAL = datetime.timedelta(hours=1)


# ── triggers and next run ──────────────────────────────────────────────────────


def build_trigger(schedule) -> CronTrigger:
    """Build an IST CronTrigger from a BackupSchedule (or an object with its fields).

    Raises ValueError for an unknown frequency or an invalid cron expression."""
    if schedule.frequency == "custom":
        parts = (schedule.cron_expression or "").strip().split()
        if len(parts) != 5:
            raise ValueError(
                f"Invalid cron expression '{schedule.cron_expression}'. "
                "Expected 5 fields: minute hour day month weekday"
            )
        minute, hour, day, month, day_of_week = parts
        return CronTrigger(
            minute=minute,
            hour=hour,
            day=day,
            month=month,
            day_of_week=day_of_week,
            timezone=SCHEDULE_TZ,
        )

    if schedule.frequency == "daily":
        return CronTrigger(hour=schedule.hour, minute=schedule.minute, timezone=SCHEDULE_TZ)

    if schedule.frequency == "weekly":
        dow = schedule.day_of_week if schedule.day_of_week is not None else 0
        return CronTrigger(
            day_of_week=dow, hour=schedule.hour, minute=schedule.minute, timezone=SCHEDULE_TZ
        )

    if schedule.frequency == "monthly":
        dom = schedule.day_of_month if schedule.day_of_month is not None else 1
        return CronTrigger(
            day=dom, hour=schedule.hour, minute=schedule.minute, timezone=SCHEDULE_TZ
        )

    raise ValueError(f"Unknown frequency: {schedule.frequency}")


def check_min_interval(trigger, now=None, samples=48):
    """Refuse a trigger that fires more often than MIN_INTERVAL.

    Looks at the next `samples` fire times (two days of hourly runs)."""
    previous = trigger.get_next_fire_time(None, now or timezone.now())
    for _ in range(samples):
        if previous is None:
            return
        following = trigger.get_next_fire_time(previous, previous + datetime.timedelta(seconds=1))
        if following is not None and following - previous < MIN_INTERVAL:
            raise ValueError("Backups can run at most once an hour.")
        previous = following


def next_run_time(schedule, now=None):
    """When this schedule next fires (aware datetime), or None if disabled."""
    if not getattr(schedule, "enabled", True):
        return None
    return build_trigger(schedule).get_next_fire_time(None, now or timezone.now())


def refresh_next_run(schedule):
    """Store the schedule's next run time. Raises ValueError for a bad schedule."""
    schedule.next_run_at = next_run_time(schedule)
    schedule.save(update_fields=["next_run_at"])


def describe(schedule) -> str:
    """One line for logs and `run_backup_scheduler --list`."""
    if schedule.frequency == "custom":
        when = f"cron '{schedule.cron_expression}' {SCHEDULE_TZ_LABEL}"
    else:
        when = f"{schedule.frequency} at {schedule.hour:02d}:{schedule.minute:02d} {SCHEDULE_TZ_LABEL}"
    return f"{schedule.db_name}: {when}"


# ── the job ────────────────────────────────────────────────────────────────────


def run_scheduled_backup(db_name: str, schedule_id: str):
    """
    The job the scheduler service runs for a schedule.
    Runs pg_dump synchronously (already in a worker thread of the scheduler),
    records the result as a BackupRecord, enforces retain_last_n, and updates
    the schedule's last_run_at / next_run_at.
    """
    # Import here to avoid circular imports at module load time
    import os
    import subprocess

    from .views.backups import (
        _alias_for_db_name,
        _dump_path,
        _encrypt_file_in_place,
        _get_db_config,
        _get_fernet,
        _pg_env,
    )
    from .models import BackupRecord, BackupSchedule

    # A long-running process: drop connections the server has since closed.
    close_old_connections()
    logger.info("Scheduled backup starting for db=%s", db_name)

    # Dump the database this schedule targets (main ERP or system), using that
    # database's own credentials. Only a configured database: the stored name
    # is never handed to pg_dump, which would read text such as
    # "host=... dbname=..." as a connection string and send it our password.
    alias = _alias_for_db_name(db_name)
    if alias is None:
        logger.error("Skipping scheduled backup: %r is not a configured database", db_name)
        close_old_connections()
        return
    cfg = _get_db_config(alias)
    record = BackupRecord.objects.create(db_name=db_name, status="in_progress")
    dump_path = _dump_path(db_name, record.id, record.created_at)

    cmd = [
        "pg_dump",
        "-h",
        cfg["host"],
        "-p",
        cfg["port"],
        "-U",
        cfg["user"],
        "-Fc",
        "-f",
        dump_path,
        cfg["name"],
    ]

    start = time.time()
    try:
        result = subprocess.run(
            cmd,
            env=_pg_env(cfg),
            capture_output=True,
            text=True,
            timeout=600,
        )
        elapsed_ms = int((time.time() - start) * 1000)

        if result.returncode != 0:
            record.status = "failed"
            record.error_message = result.stderr[:2000]
            record.duration_ms = elapsed_ms
            record.save()
            logger.error(
                "Scheduled backup FAILED for %s: %s", db_name, result.stderr[:200]
            )
        else:
            fernet = _get_fernet()
            if fernet:
                _encrypt_file_in_place(dump_path, fernet)
                record.encrypted = True
            file_size = os.path.getsize(dump_path) if os.path.exists(dump_path) else 0
            record.status = "success"
            record.duration_ms = elapsed_ms
            record.size_bytes = file_size
            record.file_path = dump_path
            record.save()
            logger.info(
                "Scheduled backup OK for %s — %d bytes in %dms",
                db_name,
                file_size,
                elapsed_ms,
            )
            # enforce retention policy
            _enforce_retention(db_name, schedule_id)

    except subprocess.TimeoutExpired:
        elapsed_ms = int((time.time() - start) * 1000)
        record.status = "failed"
        record.error_message = "Backup timed out after 10 minutes."
        record.duration_ms = elapsed_ms
        record.save()
        logger.error("Scheduled backup TIMED OUT for %s", db_name)
    except Exception as exc:
        elapsed_ms = int((time.time() - start) * 1000)
        record.status = "failed"
        record.error_message = str(exc)[:2000]
        record.duration_ms = elapsed_ms
        record.save()
        logger.exception("Scheduled backup EXCEPTION for %s", db_name)

    # record when it ran and when it runs next
    try:
        sched = BackupSchedule.objects.get(id=schedule_id)
        sched.last_run_at = timezone.now()
        sched.next_run_at = next_run_time(sched)
        sched.save(update_fields=["last_run_at", "next_run_at"])
    except Exception:
        logger.exception("Could not update run times for schedule %s", schedule_id)
    finally:
        close_old_connections()


def _enforce_retention(db_name: str, schedule_id: str):
    """Delete old successful backups beyond retain_last_n."""
    import os

    from .models import BackupRecord, BackupSchedule

    try:
        sched = BackupSchedule.objects.get(id=schedule_id)
        n = sched.retain_last_n
        if n <= 0:
            return
        # get all successful backups ordered newest first
        successful = BackupRecord.objects.filter(
            db_name=db_name, status="success"
        ).order_by("-created_at")
        to_delete = successful[n:]
        for b in to_delete:
            if b.file_path and os.path.exists(b.file_path):
                try:
                    os.remove(b.file_path)
                except OSError:
                    pass
            b.delete()
            logger.info("Retention: deleted old backup %s for %s", b.id, db_name)
    except Exception:
        logger.exception("Retention enforcement failed for %s", db_name)


# ── the scheduler service ──────────────────────────────────────────────────────


def _job_id(db_name: str) -> str:
    return f"backup_{db_name}"


def _fingerprint(schedule):
    return (
        str(schedule.id),
        schedule.frequency,
        schedule.hour,
        schedule.minute,
        schedule.day_of_week,
        schedule.day_of_month,
        schedule.cron_expression,
    )


def sync_jobs(scheduler):
    """Make the scheduler's jobs match the enabled BackupSchedules.

    Adds new schedules, replaces edited ones, and removes disabled or deleted
    ones. An unchanged schedule keeps its job (and its pending run). A schedule
    that cannot be turned into a trigger is logged and skipped."""
    from .models import BackupSchedule

    close_old_connections()
    # What each job was built from, so an unchanged schedule is left alone.
    if not hasattr(scheduler, "_fusion_fingerprints"):
        scheduler._fusion_fingerprints = {}
    fingerprints = scheduler._fusion_fingerprints
    wanted = {}
    for sched in BackupSchedule.objects.filter(enabled=True):
        wanted[_job_id(sched.db_name)] = sched

    for job in scheduler.get_jobs():
        if job.id.startswith("backup_") and job.id not in wanted:
            scheduler.remove_job(job.id)
            fingerprints.pop(job.id, None)
            logger.info("Removed scheduled backup job %s", job.id)

    for job_id, sched in wanted.items():
        fingerprint = _fingerprint(sched)
        job = scheduler.get_job(job_id)
        if job is not None and fingerprints.get(job_id) == fingerprint:
            continue
        from .views.backups import _alias_for_db_name

        if _alias_for_db_name(sched.db_name) is None:
            logger.error("Skipping schedule %r: not a configured database", sched.db_name)
            continue
        try:
            trigger = build_trigger(sched)
            check_min_interval(trigger)
        except ValueError:
            logger.exception("Skipping schedule %s: invalid timing", sched.db_name)
            continue
        scheduler.add_job(
            run_scheduled_backup,
            trigger=trigger,
            id=job_id,
            name=f"Backup {sched.db_name}",
            kwargs={"db_name": sched.db_name, "schedule_id": str(sched.id)},
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,  # run up to 1h late after a restart
        )
        fingerprints[job_id] = fingerprint
        logger.info("Scheduled %s", describe(sched))
        try:
            sched.next_run_at = trigger.get_next_fire_time(None, timezone.now())
            sched.save(update_fields=["next_run_at"])
        except Exception:
            logger.exception("Could not store next run for %s", sched.db_name)


def acquire_single_runner_lock(path):
    """Take an exclusive, non-blocking lock on `path`.

    Returns the open file (keep it open to hold the lock) or None if another
    process already holds it. The lock goes away when the process exits."""
    handle = open(path, "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


# ── faculty status: apply changes whose date has come ─────────────────────────

FACULTY_STATUS_JOB_ID = "faculty_status_apply"


def run_faculty_status_job():
    """Apply due faculty status changes. Never raises: the backup scheduler
    must keep running whatever happens here."""
    from .services import faculty_status

    close_old_connections()
    try:
        changed = faculty_status.apply_due()
        logger.info("Faculty status: %s account(s) changed", changed)
    except Exception:
        logger.exception("Faculty status: applying due changes failed")
    finally:
        close_old_connections()


def register_faculty_status_job(sched):
    """Daily at 00:05 IST, just after a new day's changes become due."""
    sched.add_job(
        run_faculty_status_job,
        CronTrigger(hour=0, minute=5, timezone=SCHEDULE_TZ),
        id=FACULTY_STATUS_JOB_ID,
        coalesce=True,
        # A late wake-up (VM paused, busy box) must still run, not skip the day.
        misfire_grace_time=6 * 3600,
        max_instances=1,
        replace_existing=True,
    )
