"""Role history: every role given or taken away on globals_holdsdesignation.

The rows are written by a database trigger (Backend/ops/role_history.sql), so
changes made outside the System Admin are caught too. This module installs
that script, tags the System Admin's own changes with the operator, and turns
the events into periods for the Role History page.
"""
import datetime
from contextlib import contextmanager

from django.conf import settings
from django.db import connections, transaction
from django.utils import timezone

from ..models.erp import AuthUser, RoleHistory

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


# ---------------------------------------------------------------------------
# Periods for the Role History page
# ---------------------------------------------------------------------------
SYSADMIN_APP = "fusion_sysadmin"
RESTORE_APP = "database restore"
INITIAL_NOTE = "initial load"
STUDENT_ROLE = "student"
STATES = ("all", "holding", "removed")


def source_label(row):
    """Where a change came from, as the page shows it."""
    if row.note == INITIAL_NOTE:
        return "Held when tracking started"
    if row.app == SYSADMIN_APP:
        return f"System Admin: {row.actor}" if row.actor else "System Admin"
    if row.app == RESTORE_APP:
        return f"Database restore: {row.actor}" if row.actor else "Database restore"
    if not row.app:
        return "Fusion app"
    return f"Database: {row.app} ({row.db_user})"


def format_duration(start, end):
    if start is None or end is None:
        return ""
    seconds = max(0, (end - start).total_seconds())
    if seconds < 3600:
        return "< 1 h"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h"
    days = int(seconds // 86400)
    if days < 31:
        return "1 day" if days == 1 else f"{days} days"
    if days < 365:
        return f"{days // 30} mo"
    years, months = days // 365, (days % 365) // 30
    return f"{years} yr {months} mo" if months else f"{years} yr"


def _key(row):
    return (row.user_id, row.designation_id if row.designation_id is not None else row.designation)


def _pair(events):
    """Turn ordered events into [(assigned_row or None, removed_row or None)]."""
    open_by_key, pairs = {}, []
    for row in events:
        key = _key(row)
        if row.action == "assigned":
            if key not in open_by_key:          # a second 'assigned' while open is ignored
                open_by_key[key] = len(pairs)
                pairs.append([row, None])
        elif row.action == "removed":
            index = open_by_key.pop(key, None)
            if index is None:
                pairs.append([None, row])       # removed with no recorded start
            else:
                pairs[index][1] = row
    return pairs


def _ordered_events():
    return RoleHistory.objects.order_by("changed_at", "id")


def open_periods():
    """{(user_id, designation key): assigned row} for roles still held per history."""
    return {_key(a): a for a, r in _pair(_ordered_events()) if a is not None and r is None}


def tracking_active(using="default"):
    """Whether the trigger is installed; None when the ERP database is not Postgres."""
    conn = connections[using]
    if conn.vendor != "postgresql":
        return None
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'sysadmin_role_history_trg' "
            "AND NOT tgisinternal AND tgenabled <> 'D')")
        return bool(cursor.fetchone()[0])


def _iso(value):
    return value.isoformat() if value else None


def _day_bounds(date_from, date_to):
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.datetime.combine(date_from, datetime.time.min), tz) if date_from else None
    end = timezone.make_aware(datetime.datetime.combine(date_to, datetime.time.max), tz) if date_to else None
    return start, end


def periods(person="", role="", state="all", date_from=None, date_to=None, include_students=False):
    events = list(_ordered_events())
    pairs = _pair(events)
    user_ids = {row.user_id for pair in pairs for row in pair if row is not None and row.user_id is not None}
    names = {u.id: f"{u.first_name} {u.last_name}".strip() or u.username
             for u in AuthUser.objects.filter(id__in=user_ids).only("id", "first_name", "last_name", "username")}
    term = (person or "").strip().lower()
    start_bound, end_bound = _day_bounds(date_from, date_to)

    results = []
    for assigned, removed in pairs:
        row = assigned or removed
        role_name = row.designation or ""
        if not include_students and role_name.lower() == STUDENT_ROLE:
            continue
        if role and role_name != role:
            continue
        if state == "holding" and removed is not None:
            continue
        if state == "removed" and removed is None:
            continue
        start = assigned.changed_at if assigned else None
        end = removed.changed_at if removed else None
        if end_bound and start and start > end_bound:
            continue
        if start_bound and end and end < start_bound:
            continue
        username = row.username or (f"#{row.user_id}" if row.user_id is not None else "unknown")
        full_name = names.get(row.user_id, username)
        if term and term not in username.lower() and term not in full_name.lower():
            continue
        acting = row.working_username if row.working_username and row.working_username != row.username else ""
        results.append({
            "username": username,
            "full_name": full_name,
            "role": role_name,
            "assigned_at": _iso(start),
            "assigned_exact": not (assigned is not None and assigned.note == INITIAL_NOTE),
            "removed_at": _iso(end),
            "duration": format_duration(start, end or timezone.now()) if start else "",
            "assigned_by": source_label(assigned) if assigned else "unknown (before tracking)",
            "removed_by": source_label(removed) if removed else "",
            "acting": acting,
        })

    # Newest assignment first; periods with no recorded start go last.
    results.sort(key=lambda r: r["assigned_at"] or "", reverse=True)
    results.sort(key=lambda r: r["assigned_at"] is None)
    loaded = [row.recorded_at for row in events if row.note == INITIAL_NOTE]
    return {
        "success": True,
        "results": results,
        "count": len(results),
        "roles": sorted({row.designation for row in events if row.designation}),
        "tracking_started": _iso(min(loaded)) if loaded else None,
        "tracking_active": tracking_active(),
    }
