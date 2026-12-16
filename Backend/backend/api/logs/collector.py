"""The log collector's loop (run by ``manage.py run_log_collector``).

Every round: read each source from its saved position, parse, ingest, then
save the new position (only after the rows are committed). Once a minute a
health snapshot; once an hour rows older than LOGS_RETENTION_DAYS go.
"""
import datetime
import logging

from django.conf import settings
from django.utils import timezone

from ..models import AuditChange, AuditSeal, CollectorState, HealthSnapshot, LogEvent, RequestLog
from . import probes
from . import audit_source
from .audit_source import AuditStagingSource, store_audit_rows
from .ingest import ingest_events, ingest_requests
from .parse import parse_journal_entry, parse_nginx_line
from .probes import default_unit_runner
from .sources import JournalSource, NginxFileSource

logger = logging.getLogger("api.logs.collector")

DB = "system_db"
HEALTH_EVERY = datetime.timedelta(seconds=60)
PURGE_EVERY = datetime.timedelta(hours=1)
PURGE_BATCH = 5000
MAX_BACKOFF = 300
AUDIT_CHECK_EVERY = datetime.timedelta(hours=1)
SEAL_AFTER = datetime.time(0, 10)  # IST: a day is sealed once its last rows have been copied
SEAL_RETRY = datetime.timedelta(minutes=30)


def build_sources():
    return [JournalSource(list(settings.LOGS_JOURNAL_UNITS)),
            NginxFileSource(settings.LOGS_NGINX_JSON_PATH),
            AuditStagingSource()]


class Collector:
    def __init__(self, sources=None, unit_runner=None, now=timezone.now):
        self.sources = build_sources() if sources is None else sources
        self.unit_runner = unit_runner or default_unit_runner
        self.now = now
        self.unit_apps = dict(settings.LOGS_JOURNAL_UNITS)
        self._last_health = None
        self._last_purge = None
        self._failures = {}  # source name -> (count, retry_after)
        self._last_audit_check = None
        self._seal_tried = (None, None)  # (day, when) of the last attempt
        self._archived_day = None

    def run_once(self):
        now = self.now()
        for source in self.sources:
            self._read_source(source, now)
        CollectorState.objects.using(DB).update_or_create(name="heartbeat", defaults={"heartbeat_at": now})
        if self._last_health is None or now - self._last_health >= HEALTH_EVERY:
            self._last_health = now
            self.take_snapshot(now)
        if self._last_purge is None or now - self._last_purge >= PURGE_EVERY:
            self._last_purge = now
            self.purge()
        if self._last_audit_check is None or now - self._last_audit_check >= AUDIT_CHECK_EVERY:
            self._last_audit_check = now
            self._guard("audit chain check", self.verify_audit)
            self._guard("journald suppressed count", self.count_suppressed)
        self._guard("audit seal", self.seal_if_due)
        self._guard("audit archive", self.archive_if_due)

    def _guard(self, what, func):
        try:
            func()
        except Exception:
            logger.exception("Audit task failed: %s", what)

    def _save_state(self, name, position):
        CollectorState.objects.using(DB).update_or_create(name=name, defaults={"position": position})

    def verify_audit(self):
        """Recheck new audit rows (and a sample of old ones) and every seal; a break stays flagged."""
        state = CollectorState.objects.using(DB).filter(name="audit_chain").first()
        position = dict(state.position) if state else {}
        bad = audit_source.verify_chain(since_id=position.get("verified_id"))
        if bad is not None:
            position["broken_at"] = position.get("broken_at") or bad
        else:
            latest = AuditChange.objects.using(DB).order_by("-id").values_list("id", flat=True).first()
            if latest:
                position["verified_id"] = latest
        seal_day = audit_source.check_seals()
        if seal_day:
            position["seal_broken"] = position.get("seal_broken") or seal_day
        self._save_state("audit_chain", position)

    def count_suppressed(self):
        self._save_state("journal_suppressed", {"count": audit_source.suppressed_count(self.unit_runner)})

    def seal_if_due(self):
        """Seal and email the previous IST day once it is over (from 00:10); retry a failed
        email every 30 minutes."""
        now = self.now().astimezone(probes.IST)
        day = now.date() - datetime.timedelta(days=1 if now.time() >= SEAL_AFTER else 2)
        if AuditSeal.objects.using(DB).filter(day=day).exclude(emailed_at=None).exists():
            return
        if not AuditSeal.objects.using(DB).exists():
            first = AuditChange.objects.using(DB).order_by("id").values_list("at", flat=True).first()
            if first is None or day < first.astimezone(probes.IST).date():
                return  # the audit had not started on that day
        tried_day, tried_at = self._seal_tried
        if tried_day == day and now - tried_at < SEAL_RETRY:
            return
        self._seal_tried = (day, now)
        audit_source.seal_day(day)

    def archive_if_due(self):
        """Once a day: move months past AUDIT_RETENTION_DAYS (earlier when the disk is short)."""
        now = self.now()
        today = now.astimezone(probes.IST).date()
        if self._archived_day == today:
            return
        self._archived_day = today
        try:
            free = probes.disk()[0]
        except Exception:
            free = None
        errors = []
        for year, month in audit_source.archive_due(now, free):
            result = audit_source.archive_month(year, month)
            if result["error"]:
                errors.append(f"{year}-{month:02d}: {result['error']}")
                break  # keep months in order: never archive a later month past a failed one
        self._save_state("audit_archive", {"error": "; ".join(errors), "at": now.isoformat()})

    def _read_source(self, source, now):
        count, retry_after = self._failures.get(source.name, (0, None))
        if retry_after and now < retry_after:
            return
        try:
            state = CollectorState.objects.using(DB).filter(name=source.name).first()
            items, position = source.read(state.position if state else {})
            if source.kind == "journal":
                ingest_events([parse_journal_entry(e, self.unit_apps) for e in items])
            elif source.kind == "audit":
                store_audit_rows(items)
            else:
                ingest_requests([parse_nginx_line(line) for line in items])
            CollectorState.objects.using(DB).update_or_create(name=source.name, defaults={"position": position})
        except Exception:
            count += 1
            delay = min(MAX_BACKOFF, 5 * 2 ** count)
            self._failures[source.name] = (count, now + datetime.timedelta(seconds=delay))
            logger.exception("Log source %s failed (attempt %d); retrying in %ds", source.name, count, delay)
            return
        self._failures.pop(source.name, None)

    def take_snapshot(self, now=None):
        now = now or self.now()
        values = {"ts": now}
        try:
            values["units"] = probes.unit_states(list(self.unit_apps), runner=self.unit_runner)
        except Exception:
            logger.exception("Health probe failed: units")
        try:
            values["disk_free_bytes"], values["disk_total_bytes"] = probes.disk()
        except Exception:
            logger.exception("Health probe failed: disk")
        try:
            values["erp_db_bytes"], values["system_db_bytes"] = probes.db_sizes()
        except Exception:
            logger.exception("Health probe failed: database sizes")
        try:
            values["sysadmin_backup_at"], values["sysadmin_backup_ok"] = probes.sysadmin_backup(now)
        except Exception:
            logger.exception("Health probe failed: System Admin backup")
        try:
            nightly = probes.nightly_backup(settings.LOGS_NIGHTLY_BACKUP_LOG, now=now)
            values["nightly_backup_at"], values["nightly_backup_state"] = nightly["at"], nightly["state"]
        except Exception:
            logger.exception("Health probe failed: nightly backup")
        try:
            values["audit"] = audit_source.audit_health()
        except Exception:
            logger.exception("Health probe failed: audit")
        return HealthSnapshot.objects.using(DB).create(**values)

    def purge(self):
        cutoff = self.now() - datetime.timedelta(days=settings.LOGS_RETENTION_DAYS)
        for model in (LogEvent, RequestLog, HealthSnapshot):
            while True:
                ids = list(model.objects.using(DB).filter(ts__lt=cutoff)
                           .values_list("id", flat=True)[:PURGE_BATCH])
                if not ids:
                    break
                model.objects.using(DB).filter(id__in=ids).delete()
