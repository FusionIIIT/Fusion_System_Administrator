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
