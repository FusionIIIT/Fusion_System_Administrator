"""Health probes for the collector's once-a-minute snapshot. Each returns a
state, never raises for an unavailable check ("unknown" / None instead)."""
import datetime
import re
import shutil
import subprocess

from django.db import connections
from django.utils import timezone

STALE_AFTER = datetime.timedelta(hours=26)
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
_KNOWN = {"active", "inactive", "failed"}


def default_unit_runner(argv, **kwargs):
    return subprocess.run(argv, capture_output=True, text=True, timeout=5, **kwargs)


def unit_states(units, runner=default_unit_runner):
    """unit -> "active" | "inactive" | "failed" | "unknown" (``systemctl is-active``)."""
    states = {}
    for unit in units:
        try:
            out = (runner(["systemctl", "is-active", unit]).stdout or "").strip()
        except Exception:
            out = ""
        states[unit] = out if out in _KNOWN else "unknown"
    return states


def disk(path="/"):
    usage = shutil.disk_usage(path)
    return usage.free, usage.total


def db_sizes():
    """(ERP bytes, system_db bytes); None where the database is not PostgreSQL."""
    sizes = []
    for alias in ("default", "system_db"):
        conn = connections[alias]
        if conn.vendor != "postgresql":
            sizes.append(None)
            continue
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_database_size(current_database())")
                sizes.append(cur.fetchone()[0])
        except Exception:
            sizes.append(None)
    return tuple(sizes)


def sysadmin_backup(now=None):
    """(time of the latest successful System Admin backup, fresh within 26 hours)."""
    from ..models import BackupRecord

    now = now or timezone.now()
    latest = (BackupRecord.objects.filter(status="success").order_by("-created_at")
              .values_list("created_at", flat=True).first())
    return latest, bool(latest and now - latest <= STALE_AFTER)


_LINE_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (.*)$")
_IGNORED = ("Another backup is already running",)  # a second start that stepped aside


def nightly_backup(log_path, now=None):
    """The last run of ~/db_backup.sh, from its log (times there are IST).

    ok: copied to the Dell NAS and verified; local_only: kept on this server
    only; failed: an ERROR line, or no run within 26 hours; unknown: no log."""
    now = now or timezone.now()
    try:
        with open(log_path, "rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 65536))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return {"at": None, "state": "unknown"}
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if "Starting backup:" in ln]
    if not starts:
        return {"at": None, "state": "unknown"}
    run = lines[starts[-1]:]
    match = _LINE_TIME.match(run[0])
    at = None
    if match:
        at = datetime.datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    if at is None or now - at > STALE_AFTER:
        return {"at": at, "state": "failed"}
    body = [ln for ln in run if not any(skip in ln for skip in _IGNORED)]
    if any(" ERROR:" in ln for ln in body):
        state = "failed"
    elif any("Dell backup verified successfully" in ln for ln in body):
        state = "ok"
    elif any("Local backup retained" in ln for ln in body):
        state = "local_only"
    else:
        state = "unknown"  # still running, or the log was cut short
    return {"at": at, "state": state}
