"""Role history: every role given or taken away on globals_holdsdesignation.

The rows are written by a database trigger (Backend/ops/role_history.sql), so
changes made outside the System Admin are caught too. This module installs
that script, tags the System Admin's own changes with the operator, and turns
the events into periods for the Role History page.
"""
from django.conf import settings
from django.db import connections

INSTALL_SQL = settings.BASE_DIR / "ops" / "role_history.sql"


def install(using="default"):
    """Create or refresh the history table, trigger and initial load (idempotent)."""
    sql = INSTALL_SQL.read_text()
    with connections[using].cursor() as cursor:
        cursor.execute(sql)
