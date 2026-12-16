"""Install the data-change audit (ops/audit.sql) and attach it to ERP tables.

Run by ``manage.py audit_install``, after every Fusion migrate (new tables need
the trigger too). Must run as the owner of the ERP tables: CREATE TRIGGER needs it.
"""
import logging

from django.conf import settings
from django.db import connections, transaction
from django.db.utils import OperationalError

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

_HAS_TRIGGER = """
SELECT 1 FROM pg_trigger
 WHERE tgname = %s AND tgrelid = quote_ident(%s)::regclass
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


def attach_all(using="default"):
    """Attach the audit triggers to every table that lacks them. Returns the tables newly attached.

    A table whose lock is not granted within 5 seconds is skipped (and stays in
    ``uncovered()``) instead of stopping the run: Fusion keeps working meanwhile.
    """
    conn = connections[using]
    newly = []
    with conn.cursor() as cursor:
        _mask_bytea_columns(cursor)
        tables = _candidates(cursor)
    for table in tables:
        try:
            with transaction.atomic(using=using), conn.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '5s'")
                quoted = conn.ops.quote_name(table)
                added = False
                if not _has(cursor, ROW_TRIGGER, table):
                    cursor.execute(
                        f"CREATE TRIGGER {ROW_TRIGGER} AFTER INSERT OR UPDATE OR DELETE ON {quoted} "
                        "FOR EACH ROW EXECUTE PROCEDURE fusion_audit_fn()")
                    added = True
                if not _has(cursor, TRUNCATE_TRIGGER, table):
                    cursor.execute(
                        f"CREATE TRIGGER {TRUNCATE_TRIGGER} AFTER TRUNCATE ON {quoted} "
                        "FOR EACH STATEMENT EXECUTE PROCEDURE fusion_audit_truncate_fn()")
                    added = True
                if added:
                    newly.append(table)
        except OperationalError as exc:
            logger.warning("Audit trigger not attached to %s: %s", table, exc)
    return newly


def uncovered(using="default"):
    """Tables that should be audited but lack the row trigger."""
    with connections[using].cursor() as cursor:
        cursor.execute("SELECT to_regclass('fusion_audit_exclude') IS NOT NULL")
        if not cursor.fetchone()[0]:
            return []
        return [t for t in _candidates(cursor) if not _has(cursor, ROW_TRIGGER, t)]
