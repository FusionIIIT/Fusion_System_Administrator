"""Install the data-change audit (ops/audit.sql) and attach it to ERP tables.

Run by ``manage.py audit_install``, after every Fusion migrate (new tables need
the trigger too). Must run as the owner of the ERP tables: CREATE TRIGGER needs it.
"""
import logging

from django.conf import settings
from django.db import connections, transaction
from django.db.utils import DatabaseError

logger = logging.getLogger(__name__)

INSTALL_SQL = settings.BASE_DIR / "ops" / "audit.sql"
ROW_TRIGGER = "fusion_audit_trg"
TRUNCATE_TRIGGER = "fusion_audit_truncate_trg"

# Public base tables that should carry the trigger (not excluded).
_CANDIDATES = """
SELECT t.table_name
  FROM information_schema.tables t
 WHERE t.table_schema = 'public' AND t.table_type = 'BASE TABLE'
   AND NOT EXISTS (SELECT 1 FROM fusion_audit_exclude e WHERE t.table_name LIKE e.pattern)
 ORDER BY t.table_name
"""

# Excluded public tables that still carry a trigger (attached before the exclusion).
_EXCLUDED_WITH_TRIGGER = """
SELECT DISTINCT c.relname
  FROM pg_trigger g
  JOIN pg_class c ON c.oid = g.tgrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public' AND g.tgname IN (%s, %s)
   AND EXISTS (SELECT 1 FROM fusion_audit_exclude e WHERE c.relname LIKE e.pattern)
 ORDER BY c.relname
"""

_HAS_TRIGGER = """
SELECT 1 FROM pg_trigger
 WHERE tgname = %s AND tgrelid = quote_ident(%s)::regclass
"""

_TRIGGER_ARGS = """
SELECT tgargs FROM pg_trigger
 WHERE tgname = %s AND tgrelid = quote_ident(%s)::regclass
"""

_PRIMARY_KEY = """
SELECT a.attname
  FROM pg_index i
  JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey)
 WHERE i.indrelid = quote_ident(%s)::regclass AND i.indisprimary
 ORDER BY array_position(i.indkey::int2[], a.attnum)
"""


def install(using="default"):
    """Create or refresh the staging, mask and exclude tables and the trigger functions."""
    with connections[using].cursor() as cursor:
        cursor.execute(INSTALL_SQL.read_text())


def _candidates(cursor):
    cursor.execute(_CANDIDATES)
    return [r[0] for r in cursor.fetchall()]


def _has(cursor, trigger, table):
    cursor.execute(_HAS_TRIGGER, [trigger, table])
    return cursor.fetchone() is not None


def _mask_bytea_columns(cursor):
    """Every bytea column is stored as changed + size + fingerprint, never its content."""
    cursor.execute("""
        INSERT INTO fusion_audit_mask (tbl, col, mode)
        SELECT c.table_name, c.column_name, 'blob'
          FROM information_schema.columns c
         WHERE c.table_schema = 'public' AND c.data_type = 'bytea'
        ON CONFLICT DO NOTHING
    """)


def _ident(name):
    return '"' + name.replace('"', '""') + '"'


def _literal(text):
    return "'" + text.replace("'", "''") + "'"


def _primary_key(cursor, table):
    cursor.execute(_PRIMARY_KEY, [table])
    return [r[0] for r in cursor.fetchall()]


def _trigger_args(cursor, trigger, table):
    """The row trigger's arguments, or None when the table has no such trigger."""
    cursor.execute(_TRIGGER_ARGS, [trigger, table])
    row = cursor.fetchone()
    if row is None:
        return None
    raw = bytes(row[0] or b"")
    return [a.decode() for a in raw.split(b"\x00") if a]


def _attach(cursor, table, keys):
    """Create (or re-create, when its key columns differ) both triggers on one table.
    Returns True when anything was created."""
    quoted = _ident(table)
    added = False
    if _trigger_args(cursor, ROW_TRIGGER, table) != keys:
        cursor.execute(f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {quoted}")
        args = ", ".join(_literal(k) for k in keys)
        cursor.execute(
            f"CREATE TRIGGER {ROW_TRIGGER} AFTER INSERT OR UPDATE OR DELETE ON {quoted} "
            f"FOR EACH ROW EXECUTE PROCEDURE fusion_audit_fn({args})")
        added = True
    if not _has(cursor, TRUNCATE_TRIGGER, table):
        cursor.execute(
            f"CREATE TRIGGER {TRUNCATE_TRIGGER} AFTER TRUNCATE ON {quoted} "
            "FOR EACH STATEMENT EXECUTE PROCEDURE fusion_audit_truncate_fn()")
        added = True
    return added


def detach_excluded(using="default"):
    """Take both triggers off every excluded table that still has one. Returns those tables."""
    conn = connections[using]
    with conn.cursor() as cursor:
        cursor.execute(_EXCLUDED_WITH_TRIGGER, [ROW_TRIGGER, TRUNCATE_TRIGGER])
        tables = [r[0] for r in cursor.fetchall()]
    for table in tables:
        with transaction.atomic(using=using), conn.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '5s'")
            quoted = _ident(table)
            cursor.execute(f"DROP TRIGGER IF EXISTS {ROW_TRIGGER} ON {quoted}")
            cursor.execute(f"DROP TRIGGER IF EXISTS {TRUNCATE_TRIGGER} ON {quoted}")
    return tables


def attach_all(using="default"):
    """Attach the audit triggers to every table that lacks them. Returns the tables newly attached.

    A table whose lock is not granted within 5 seconds is skipped (and stays in
    ``uncovered()``) instead of stopping the run: Fusion keeps working meanwhile.
    """
    conn = connections[using]
    newly = []
    detach_excluded(using)
    with conn.cursor() as cursor:
        _mask_bytea_columns(cursor)
        tables = _candidates(cursor)
    for table in tables:
        try:
            with transaction.atomic(using=using), conn.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '5s'")
                if _attach(cursor, table, _primary_key(cursor, table)):
                    newly.append(table)
        except DatabaseError as exc:
            # A busy table (lock timeout) or one this user does not own: skip it,
            # it stays in uncovered(), and carry on with the rest.
            logger.warning("Audit trigger not attached to %s: %s", table, exc)
    return newly


def uncovered(using="default"):
    """Tables that should be audited but lack the row trigger."""
    with connections[using].cursor() as cursor:
        cursor.execute("SELECT to_regclass('fusion_audit_exclude') IS NOT NULL")
        if not cursor.fetchone()[0]:
            return []
        cursor.execute(_CANDIDATES.replace(
            "ORDER BY", "AND NOT EXISTS (SELECT 1 FROM pg_trigger g WHERE g.tgname = %s "
            "AND g.tgrelid = quote_ident(t.table_name)::regclass)\n ORDER BY"), [ROW_TRIGGER])
        return [r[0] for r in cursor.fetchall()]
