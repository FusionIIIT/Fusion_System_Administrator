"""The logs dashboard's store, in system_db (see backend/routers.py).

Rows are written only by the log collector (``run_log_collector``), already
masked, and kept for LOGS_RETENTION_DAYS. The page reads them; the only thing
staff can change is an issue's status.
"""
from django.db import models

APP_CHOICES = [("fusion", "Fusion"), ("sysadmin", "System Admin")]
LEVEL_CHOICES = [(v, v) for v in ("debug", "info", "warning", "error", "critical")]
KIND_CHOICES = [("log", "Log line"), ("deploy", "Deploy"), ("service", "Service start/stop")]
ISSUE_STATUS_CHOICES = [("open", "Open"), ("resolved", "Resolved"), ("ignored", "Ignored")]


class LogIssue(models.Model):
    """Identical errors grouped by fingerprint (see api/logs/parse.py)."""

    fingerprint = models.CharField(max_length=40, unique=True)
    app = models.CharField(max_length=10, choices=APP_CHOICES)
    exc_type = models.CharField(max_length=200, blank=True, default="")
    title = models.CharField(max_length=200, blank=True, default="")
    culprit = models.CharField(max_length=300, blank=True, default="")
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField(db_index=True)
    count = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=ISSUE_STATUS_CHOICES, default="open")
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.CharField(max_length=150, blank=True, default="")
    status_changed_by = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        db_table = "logs_issue"
        ordering = ["-last_seen"]


class LogEvent(models.Model):
    """One stored journal line: warning and above, deploys and service events."""

    ts = models.DateTimeField()
    app = models.CharField(max_length=10, choices=APP_CHOICES)
    unit = models.CharField(max_length=100, blank=True, default="")
    level = models.CharField(max_length=10, choices=LEVEL_CHOICES)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default="log")
    logger = models.CharField(max_length=200, blank=True, default="")
    message = models.CharField(max_length=2000, blank=True, default="")
    method = models.CharField(max_length=10, blank=True, default="")
    path = models.CharField(max_length=2000, blank=True, default="")
    path_pattern = models.CharField(max_length=500, blank=True, default="")
    status = models.PositiveSmallIntegerField(null=True, blank=True)
    user = models.CharField(max_length=150, blank=True, default="")
    ip = models.CharField(max_length=64, blank=True, default="")
    request_id = models.CharField(max_length=64, blank=True, default="")
    exc_type = models.CharField(max_length=200, blank=True, default="")
    traceback = models.TextField(blank=True, default="")
    issue = models.ForeignKey(LogIssue, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="events")
    source_cursor = models.CharField(max_length=255, unique=True)

    class Meta:
        db_table = "logs_event"
        ordering = ["-ts", "-id"]
        indexes = [
            models.Index(fields=["ts"], name="logs_event_ts_idx"),
            models.Index(fields=["app", "level", "ts"], name="logs_event_app_level_idx"),
            models.Index(fields=["issue", "ts"], name="logs_event_issue_idx"),
            models.Index(fields=["request_id"], name="logs_event_reqid_idx"),
            models.Index(fields=["user", "ts"], name="logs_event_user_idx"),
            models.Index(fields=["ip", "ts"], name="logs_event_ip_idx"),
        ]


class RequestLog(models.Model):
    """One nginx access-log line (the fusion_json format)."""

    ts = models.DateTimeField()
    app = models.CharField(max_length=10, choices=APP_CHOICES)
    method = models.CharField(max_length=10, blank=True, default="")
    path = models.CharField(max_length=2000, blank=True, default="")
    path_pattern = models.CharField(max_length=500, blank=True, default="")
    status = models.PositiveSmallIntegerField(null=True, blank=True)
    bytes = models.BigIntegerField(null=True, blank=True)
    request_time_ms = models.PositiveIntegerField(null=True, blank=True)
    upstream_time_ms = models.PositiveIntegerField(null=True, blank=True)
    ip = models.CharField(max_length=64, blank=True, default="")
    forwarded_for = models.CharField(max_length=300, blank=True, default="")
    user_agent = models.CharField(max_length=300, blank=True, default="")
    referer = models.CharField(max_length=300, blank=True, default="")
    request_id = models.CharField(max_length=64, blank=True, default="")
    probe = models.BooleanField(default=False)
    line_key = models.CharField(max_length=40, unique=True)

    class Meta:
        db_table = "logs_request"
        ordering = ["-ts", "-id"]
        indexes = [
            models.Index(fields=["ts"], name="logs_req_ts_idx"),
            models.Index(fields=["app", "ts"], name="logs_req_app_idx"),
            models.Index(fields=["status", "ts"], name="logs_req_status_idx"),
            models.Index(fields=["path_pattern", "ts"], name="logs_req_pattern_idx"),
            models.Index(fields=["ip", "ts"], name="logs_req_ip_idx"),
            models.Index(fields=["request_id"], name="logs_req_reqid_idx"),
        ]


class HealthSnapshot(models.Model):
    """Taken by the collector once a minute."""

    ts = models.DateTimeField(db_index=True)
    units = models.JSONField(default=dict)
    disk_free_bytes = models.BigIntegerField(null=True, blank=True)
    disk_total_bytes = models.BigIntegerField(null=True, blank=True)
    erp_db_bytes = models.BigIntegerField(null=True, blank=True)
    system_db_bytes = models.BigIntegerField(null=True, blank=True)
    sysadmin_backup_at = models.DateTimeField(null=True, blank=True)
    sysadmin_backup_ok = models.BooleanField(default=False)
    nightly_backup_at = models.DateTimeField(null=True, blank=True)
    nightly_backup_state = models.CharField(max_length=12, default="unknown")

    class Meta:
        db_table = "logs_health_snapshot"
        ordering = ["-ts"]


class CollectorState(models.Model):
    """Where the collector stopped reading each source; "heartbeat" is its pulse."""

    name = models.CharField(max_length=100, unique=True)
    position = models.JSONField(default=dict)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "logs_collector_state"
