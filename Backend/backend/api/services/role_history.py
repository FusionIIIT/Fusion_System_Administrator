"""Role history: every role given or taken away on globals_holdsdesignation.

The rows are written by a database trigger (Backend/ops/role_history.sql), so
changes made outside the System Admin are caught too. This module installs
that script, tags the System Admin's own changes with the operator, and turns
the events into periods for the Role History page.
"""
from contextlib import contextmanager

from django.conf import settings
from django.db import connections, transaction

INSTALL_SQL = settings.BASE_DIR / "ops" / "role_history.sql"


def install(using="default"):
    """Create or refresh the history table, trigger and initial load (idempotent)."""
    sql = INSTALL_SQL.read_text()
    with connections[using].cursor() as cursor:
        cursor.execute(sql)


@contextmanager
def acting_as(operator, using="default"):
    """Run the enclosed role changes in one transaction tagged with ``operator``.

    The trigger reads fusion.actor. set_config(..., true) is transaction-local,
    and the previous value is put back when the block ends, so the name never
    labels a later, untagged change, even when this block is nested inside a
    longer transaction. If the block fails, rolling back undoes the setting too.
    """
    with transaction.atomic(using=using):
        conn = connections[using]
        if conn.vendor != "postgresql":
            yield
            return
        with conn.cursor() as cursor:
            cursor.execute("SELECT current_setting('fusion.actor', true)")
            previous = cursor.fetchone()[0] or ""
            cursor.execute("SELECT set_config('fusion.actor', %s, true)", [str(operator or "")[:150]])
        yield
        with conn.cursor() as cursor:
            cursor.execute("SELECT set_config('fusion.actor', %s, true)", [previous])
