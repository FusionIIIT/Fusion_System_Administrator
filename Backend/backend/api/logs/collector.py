"""The log collector's loop (run by ``manage.py run_log_collector``).

Every round: read each source from its saved position, parse, ingest, then
save the new position (only after the rows are committed). Once a minute a
health snapshot; once an hour rows older than LOGS_RETENTION_DAYS go.
"""
import datetime
import logging

from django.conf import settings
from django.utils import timezone

from ..models import CollectorState, HealthSnapshot, LogEvent, RequestLog
from . import probes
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
