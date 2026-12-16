"""The data-change audit's second half: copy staging rows into system_db.

The trigger (ops/audit.sql) writes changed rows into fusion_audit_staging in
the ERP database. Each collector round copies the lowest-id rows into
AuditChange, chaining each to the one before by hash, then deletes them from
staging. Copied rows are deleted, so the lowest ids are always the uncopied
ones; no saved position, and a restore that restarts the id sequence is safe.

The copy (system_db) and the delete (ERP) are two databases: a crash between
them leaves rows to copy again, and the unique key (staging_id, at, txid)
keeps them from being stored twice.
"""
import datetime
import hashlib
import json
import logging
import random

from django.db import connections, transaction

from ..models import AuditChange

logger = logging.getLogger(__name__)

DB = "system_db"
BATCH = 2000
CHAINED_FIELDS = ("staging_id", "at", "tbl", "op", "record_pk", "changes", "actor", "role",
                  "role_verified", "request_id", "app", "db_user", "client_addr", "txid")
_SELECT = """
SELECT id, at, tbl, op, pk, changes, actor, role, role_verified, request_id,
       app, db_user, client_addr, txid
  FROM fusion_audit_staging ORDER BY id LIMIT %s
"""


def _value(row, name):
    return row[name] if isinstance(row, dict) else getattr(row, name)


def canonical(row):
    """The text a row's hash covers: the same for a staging dict and a stored AuditChange."""
    out = {}
    for name in CHAINED_FIELDS:
        value = _value(row, name)
        if name == "at":
            value = value.astimezone(datetime.timezone.utc).isoformat(timespec="microseconds")
        out[name] = value
    return json.dumps(out, sort_keys=True, separators=(",", ":"), default=str)


def link(prev_hash, row):
    return hashlib.sha256((prev_hash + canonical(row)).encode()).hexdigest()


class AuditStagingSource:
    kind = "audit"
    name = "audit"

    def __init__(self, using="default", limit=BATCH):
        self.using = using
        self.limit = limit

    def read(self, position):
        conn = connections[self.using]
        if conn.vendor != "postgresql":
            return [], {}
        with conn.cursor() as cursor:
            cursor.execute("SELECT to_regclass('fusion_audit_staging') IS NOT NULL")
            if not cursor.fetchone()[0]:
                return [], {}  # audit not installed yet
            cursor.execute(_SELECT, [self.limit])
            cols = [d[0] for d in cursor.description]
            rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
        for row in rows:
            row["staging_id"] = row.pop("id")
            row["record_pk"] = row.pop("pk")
            if isinstance(row["changes"], str):  # Django turns off psycopg2's jsonb decoding
                row["changes"] = json.loads(row["changes"])
        return rows, {}


def _delete_staged(ids, using="default"):
    if not ids:
        return
    with connections[using].cursor() as cursor:
        cursor.execute("DELETE FROM fusion_audit_staging WHERE id = ANY(%s)", [list(ids)])


def store_audit_rows(rows, delete=True, using="default"):
    """Copy staging rows into AuditChange (hash-chained), then delete them from staging.

    Returns the number of rows newly stored.
    """
    if not rows:
        return 0
    rows = sorted(rows, key=lambda r: (r["at"], r["staging_id"]))
    with transaction.atomic(using=DB):
        existing = set(AuditChange.objects.using(DB)
                       .filter(staging_id__in=[r["staging_id"] for r in rows])
                       .values_list("staging_id", "at", "txid"))
        fresh = [r for r in rows if (r["staging_id"], r["at"], r["txid"]) not in existing]
        prev = AuditChange.objects.using(DB).order_by("-id").values_list("hash", flat=True).first() or ""
        objs = []
        for row in fresh:
            digest = link(prev, row)
            objs.append(AuditChange(**{name: row[name] for name in CHAINED_FIELDS}, prev_hash=prev, hash=digest))
            prev = digest
        AuditChange.objects.using(DB).bulk_create(objs, batch_size=500)
    if delete:
        _delete_staged([r["staging_id"] for r in rows], using=using)
    return len(objs)


def _first_bad(rows, prev_hash=None):
    """The first row (in id order) whose link or hash is wrong, or None."""
    for row in rows:
        if prev_hash is not None and row.prev_hash != prev_hash:
            return row.id
        if row.hash != link(row.prev_hash, row):
            return row.id
        prev_hash = row.hash
    return None


def verify_chain(since_id=None, sample=200):
    """Recheck the chain: every row after since_id, plus a random sample of older rows.

    Returns the id of the first row that does not match, or None.
    """
    qs = AuditChange.objects.using(DB).order_by("id")
    newer = qs.filter(id__gt=since_id) if since_id else qs
    start_prev = None
    if since_id:
        start_prev = qs.filter(id__lte=since_id).values_list("hash", flat=True).last()
    bad = _first_bad(newer.iterator(chunk_size=2000), start_prev)
    if bad is not None:
        return bad
    if since_id:
        older_ids = list(qs.filter(id__lte=since_id).values_list("id", flat=True))
        for row_id in sorted(random.sample(older_ids, min(sample, len(older_ids)))):
            row = qs.get(id=row_id)
            before = qs.filter(id__lt=row_id).values_list("hash", flat=True).last()
            if _first_bad([row], before) is not None:
                return row_id
    return None


# ---------------------------------------------------------------------------
# Daily seal, archive after AUDIT_RETENTION_DAYS, health
# ---------------------------------------------------------------------------
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def _ist_day_bounds(day):
    start = datetime.datetime(day.year, day.month, day.day, tzinfo=IST)
    return start, start + datetime.timedelta(days=1)


def seal_day(day, send=None):
    """Record the chain's state at the end of an IST day and email it off the server (once)."""
    from django.conf import settings
    from django.core.mail import send_mail
    from django.utils import timezone

    from ..models import AuditSeal

    send = send or send_mail
    seal, _ = AuditSeal.objects.using(DB).get_or_create(day=day)
    if seal.emailed_at:
        return seal
    start, end = _ist_day_bounds(day)
    rows = AuditChange.objects.using(DB).filter(at__gte=start, at__lt=end).order_by("id")
    first = rows.values_list("id", flat=True).first()
    last = rows.values_list("id", "hash").last()
    seal.count = rows.count()
    seal.first_id = first
    seal.last_id = last[0] if last else None
    # No changes that day: the chain head as it stood at the end of the day.
    seal.hash = last[1] if last else (AuditChange.objects.using(DB).filter(at__lt=end).order_by("id")
                                      .values_list("hash", flat=True).last() or "")
    recipient = getattr(settings, "AUDIT_SEAL_EMAIL", "")
    if not recipient:
        seal.email_error = "AUDIT_SEAL_EMAIL is not set"
    else:
        label = day.strftime("%d-%m-%Y")
        body = (f"Fusion data-change audit, {label} (IST).\n\n"
                f"First id: {seal.first_id or '-'}\nLast id: {seal.last_id or '-'}\n"
                f"Count: {seal.count}\nChain hash: {seal.hash or '-'}\n\n"
                "Keep this email. The System Admin compares its audit chain against these values; "
                "a mismatch means audit rows were changed after this day.\n")
        sender = getattr(settings, "DEFAULT_FROM_EMAIL", None) or getattr(settings, "EMAIL_HOST_USER", "")
        try:
            send(f"Fusion audit seal {label}: {seal.count} changes", body, sender, [recipient])
            seal.emailed_at = timezone.now()
            seal.email_error = ""
        except Exception as exc:
            seal.email_error = f"{type(exc).__name__}: {exc}"[:300]
    seal.save(using=DB)
    return seal


def _month_bounds(year, month):
    start = datetime.datetime(year, month, 1, tzinfo=IST)
    nxt = datetime.datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=IST)
    return start, nxt


def _next_month(year, month):
    return (year + (month == 12), month % 12 + 1)


def _has_rows(year, month):
    from ..models import UserAction

    start, end = _month_bounds(year, month)
    return (AuditChange.objects.using(DB).filter(at__gte=start, at__lt=end).exists()
            or UserAction.objects.using(DB).filter(ts__gte=start, ts__lt=end).exists())


def _oldest_month():
    from django.db.models import Min

    from ..models import UserAction

    times = [AuditChange.objects.using(DB).aggregate(m=Min("at"))["m"],
             UserAction.objects.using(DB).aggregate(m=Min("ts"))["m"]]
    times = [t for t in times if t]
    if not times:
        return None
    oldest = min(times).astimezone(IST)
    return (oldest.year, oldest.month)


def archive_due(now, free_bytes=None):
    """Months to archive: those wholly older than AUDIT_RETENTION_DAYS, plus the oldest
    remaining month when the disk is short (under AUDIT_EARLY_ARCHIVE_FREE_BYTES)."""
    from django.conf import settings

    month = _oldest_month()
    if month is None:
        return []
    now = now.astimezone(IST)
    cutoff = now - datetime.timedelta(days=settings.AUDIT_RETENTION_DAYS)
    current = (now.year, now.month)
    due = []
    while month < current and _month_bounds(*month)[1] <= cutoff:
        if _has_rows(*month):
            due.append(month)
        month = _next_month(*month)
    if free_bytes is not None and free_bytes < settings.AUDIT_EARLY_ARCHIVE_FREE_BYTES:
        while month < current:
            if _has_rows(*month):
                due.append(month)
                break
            month = _next_month(*month)
    return due


def _dest_ready(dest, timeout=10):
    """Whether the archive folder exists and is writable. Checked in a child process
    that is abandoned if it hangs: a dead network share blocks even a stat."""
    import subprocess

    try:
        proc = subprocess.Popen(["test", "-d", dest, "-a", "-w", dest])
    except OSError:
        return False
    try:
        return proc.wait(timeout=timeout) == 0
    except subprocess.TimeoutExpired:
        proc.kill()  # not waited for: a process stuck on a dead mount cannot be reaped
        return False


def _write_gz(path, lines):
    import gzip

    count = 0
    with gzip.open(path, "wt", encoding="utf-8") as out:
        for line in lines:
            out.write(line + "\n")
            count += 1
    return count


def _verify_gz(path, expected_lines):
    import gzip

    data = path.read_bytes()
    lines = gzip.decompress(data).decode("utf-8").count("\n")
    if lines != expected_lines:
        raise ValueError(f"{path.name}: {lines} lines read back, {expected_lines} written")
    return hashlib.sha256(data).hexdigest()


def _audit_line(row):
    out = json.loads(canonical(row))
    out.update(id=row.id, prev_hash=row.prev_hash, hash=row.hash)
    return json.dumps(out, sort_keys=True, separators=(",", ":"), default=str)


def _action_line(row):
    return json.dumps({"id": row.id, "ts": row.ts.isoformat(), "app": row.app, "kind": row.kind,
                       "user": row.user, "role": row.role, "role_verified": row.role_verified,
                       "method": row.method, "path": row.path, "status": row.status, "ip": row.ip,
                       "request_id": row.request_id}, sort_keys=True, separators=(",", ":"))


def archive_month(year, month, dest=None):
    """Write one IST month of AuditChange and UserAction rows to the archive folder,
    read the files back and check them, and only then delete the rows."""
    import os
    from pathlib import Path

    from django.conf import settings

    from ..models import UserAction

    dest = dest or settings.AUDIT_ARCHIVE_DIR
    if not _dest_ready(dest):
        return {"written": False, "deleted": 0, "error": f"Archive folder not available: {dest}"}
    start, end = _month_bounds(year, month)
    changes = AuditChange.objects.using(DB).filter(at__gte=start, at__lt=end).order_by("id")
    actions = UserAction.objects.using(DB).filter(ts__gte=start, ts__lt=end).order_by("id")
    tag = f"{year:04d}-{month:02d}"
    folder = Path(dest)
    try:
        change_ids = list(changes.values_list("id", flat=True))
        action_ids = list(actions.values_list("id", flat=True))
        for name, qs, line, ids in ((f"fusion-audit-{tag}.jsonl.gz", changes, _audit_line, change_ids),
                                    (f"user-actions-{tag}.jsonl.gz", actions, _action_line, action_ids)):
            final, tmp = folder / name, folder / f".{name}.tmp"
            written = _write_gz(tmp, (line(r) for r in qs.filter(id__in=ids).iterator(chunk_size=2000)))
            digest = _verify_gz(tmp, len(ids))
            if written != len(ids):
                raise ValueError(f"{name}: {written} rows written, {len(ids)} expected")
            os.replace(tmp, final)
            (folder / f"{name}.sha256").write_text(f"{digest}  {name}\n")
        first = changes.filter(id__in=change_ids).values_list("id", "prev_hash").first()
        last = changes.filter(id__in=change_ids).values_list("id", "hash").last()
        (folder / f"chain-{tag}.txt").write_text(
            f"first id: {first[0] if first else '-'}\nfirst prev_hash: {first[1] if first else '-'}\n"
            f"last id: {last[0] if last else '-'}\nlast hash: {last[1] if last else '-'}\n")
    except Exception as exc:
        logger.exception("Audit archive of %s failed; nothing deleted", tag)
        return {"written": False, "deleted": 0, "error": f"{type(exc).__name__}: {exc}"[:300]}
    deleted = 0
    for model, ids in ((AuditChange, change_ids), (UserAction, action_ids)):
        for i in range(0, len(ids), 5000):
            deleted += model.objects.using(DB).filter(id__in=ids[i:i + 5000]).delete()[0]
    return {"written": True, "deleted": deleted, "error": ""}


_SUPPRESSED = None


def suppressed_count(runner=None):
    """Lines journald dropped from our units in the last hour (its rate limit)."""
    import re

    from .probes import default_unit_runner

    global _SUPPRESSED
    if _SUPPRESSED is None:
        _SUPPRESSED = re.compile(r"Suppressed (\d+) messages from (fusion[\w.-]*)")
    runner = runner or default_unit_runner
    out = runner(["journalctl", "-u", "systemd-journald", "--since=-1h", "-o", "cat", "--no-pager"]).stdout or ""
    return sum(int(m.group(1)) for m in _SUPPRESSED.finditer(out))


def _table_bytes():
    conn = connections[DB]
    if conn.vendor != "postgresql":
        return 0
    with conn.cursor() as cursor:
        cursor.execute("SELECT coalesce(pg_total_relation_size(to_regclass('logs_audit_change')), 0)"
                       " + coalesce(pg_total_relation_size(to_regclass('logs_user_action')), 0)")
        return cursor.fetchone()[0]


def _free_bytes():
    from .probes import disk

    return disk()[0]


def _uncovered():
    if connections["default"].vendor != "postgresql":
        return []
    from ..services.audit import uncovered

    return uncovered()


def _state(name):
    from ..models import CollectorState

    row = CollectorState.objects.using(DB).filter(name=name).first()
    return row.position if row else {}


def audit_health():
    """The audit's state for the health strip: problems listed in "warn"."""
    from django.conf import settings

    from ..models import AuditSeal

    warn = []
    health = {"table_bytes": None, "uncovered": [], "chain_broken_at": None, "last_seal": None,
              "archive_error": "", "suppressed": 0, "warn": warn}
    for key, probe in (("table_bytes", _table_bytes), ("uncovered", _uncovered)):
        try:
            health[key] = probe()
        except Exception:
            logger.exception("Audit health probe failed: %s", key)
    try:
        free = _free_bytes()
    except Exception:
        free = None
    health["chain_broken_at"] = _state("audit_chain").get("broken_at")
    health["archive_error"] = _state("audit_archive").get("error", "")
    health["suppressed"] = _state("journal_suppressed").get("count", 0)
    seal = AuditSeal.objects.using(DB).order_by("-day").first()
    if seal:
        health["last_seal"] = {"day": seal.day.isoformat(), "emailed": bool(seal.emailed_at),
                               "error": seal.email_error}
    gb = 1024 ** 3
    if health["chain_broken_at"]:
        warn.append(f"Audit chain broken at row {health['chain_broken_at']}: rows were changed or removed")
    if health["uncovered"]:
        warn.append(f"Not audited: {', '.join(health['uncovered'][:5])}"
                    + (f" and {len(health['uncovered']) - 5} more" if len(health["uncovered"]) > 5 else ""))
    if seal and not seal.emailed_at:
        warn.append(f"Daily seal for {seal.day.strftime('%d-%m-%Y')} not emailed: {seal.email_error}")
    if health["archive_error"]:
        warn.append(f"Archive failed: {health['archive_error']}")
    if health["table_bytes"] and health["table_bytes"] > settings.AUDIT_WARN_TABLE_BYTES:
        warn.append(f"Audit tables over {settings.AUDIT_WARN_TABLE_BYTES // gb} GB")
    if free is not None and free < settings.AUDIT_WARN_FREE_BYTES:
        warn.append(f"Disk free under {settings.AUDIT_WARN_FREE_BYTES // gb} GB")
    if health["suppressed"]:
        warn.append(f"journald dropped {health['suppressed']} log lines in the last hour")
    return health
