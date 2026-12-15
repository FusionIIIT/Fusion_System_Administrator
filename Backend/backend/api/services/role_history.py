"""Role history: every role given or taken away on globals_holdsdesignation.

The rows are written by a database trigger (Backend/ops/role_history.sql), so
changes made outside the System Admin are caught too. This module installs
that script, tags the System Admin's own changes with the operator, and turns
the events into periods for the Role History page.
"""
import datetime
import logging
from contextlib import contextmanager

from django.conf import settings
from django.db import connections, transaction
from django.db.models import Min
from django.utils import timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:                     # Python 3.8: Django 4.2 installs the backport
    from backports.zoneinfo import ZoneInfo

from ..models.erp import AuthUser, GlobalsDesignation, GlobalsHoldsdesignation, RoleHistory
from ..models.role_history_buffer import RoleHistoryRestoreBuffer

logger = logging.getLogger(__name__)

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
REPAIR_APP = "role history repair"
# The page shows times in IST, so a date filter means an Indian calendar day.
DISPLAY_TZ = ZoneInfo("Asia/Kolkata")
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
    if row.app == REPAIR_APP:
        return "Role history repair"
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
    # 30-day months, capped at 11 so 360-364 days never reads "12 mo".
    if days < 365:
        return f"{min(days // 30, 11)} mo"
    years, months = days // 365, min((days % 365) // 30, 11)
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
    # Light named rows, not model instances: this runs on every page load.
    return list(RoleHistory.objects.order_by("changed_at", "id")
                .values_list("id", *HISTORY_FIELDS, named=True))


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
    tz = DISPLAY_TZ
    start = timezone.make_aware(datetime.datetime.combine(date_from, datetime.time.min), tz) if date_from else None
    end = timezone.make_aware(datetime.datetime.combine(date_to, datetime.time.max), tz) if date_to else None
    return start, end


def periods(person="", role="", state="all", date_from=None, date_to=None, include_students=False):
    if not _history_table_exists():
        # Code deployed, install not run yet: say so instead of failing.
        return {"success": True, "results": [], "count": 0, "roles": [],
                "tracking_started": None, "tracking_active": False}
    pairs = _pair(_ordered_events())
    term = (person or "").strip().lower()
    start_bound, end_bound = _day_bounds(date_from, date_to)

    kept = []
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
        kept.append((assigned, removed, row, role_name, start, end))

    # Names only for the periods that survived the other filters.
    user_ids = {k[2].user_id for k in kept if k[2].user_id is not None}
    names = {u.id: f"{u.first_name} {u.last_name}".strip() or u.username
             for u in AuthUser.objects.filter(id__in=user_ids).only("id", "first_name", "last_name", "username")}
    now = timezone.now()
    results = []
    for assigned, removed, row, role_name, start, end in kept:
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
            "duration": format_duration(start, end or now) if start else "",
            "assigned_by": source_label(assigned) if assigned else "unknown (before tracking)",
            "removed_by": source_label(removed) if removed else "",
            "acting": acting,
        })

    # Newest assignment first; periods with no recorded start go last.
    results.sort(key=lambda r: r["assigned_at"] or "", reverse=True)
    results.sort(key=lambda r: r["assigned_at"] is None)
    roles = sorted({row.designation for pair in pairs for row in pair if row is not None and row.designation})
    if not include_students:
        roles = [r for r in roles if r.lower() != STUDENT_ROLE]
    started = RoleHistory.objects.filter(note=INITIAL_NOTE).aggregate(first=Min("recorded_at"))["first"]
    return {
        "success": True,
        "results": results,
        "count": len(results),
        "roles": roles,
        "tracking_started": _iso(started),
        "tracking_active": tracking_active(),
    }


# ---------------------------------------------------------------------------
# Keeping history across a database restore
# ---------------------------------------------------------------------------
HISTORY_FIELDS = ("action", "user_id", "username", "designation_id", "designation", "working_id",
                  "working_username", "changed_at", "recorded_at", "actor", "app", "db_user", "note")


def _merge_key(row):
    return (row.action, row.user_id, row.designation_id, row.changed_at, row.recorded_at)


def _history_table_exists(using="default"):
    with connections[using].cursor() as cursor:
        return RoleHistory._meta.db_table in connections[using].introspection.table_names(cursor)


def before_restore(restore_id):
    """Copy the whole history into system_db; returns the number of rows (0 if not installed)."""
    if not _history_table_exists():
        return 0
    copies = [RoleHistoryRestoreBuffer(restore_id=restore_id, **{f: getattr(row, f) for f in HISTORY_FIELDS})
              for row in RoleHistory.objects.order_by("id").iterator()]
    RoleHistoryRestoreBuffer.objects.bulk_create(copies, batch_size=1000)
    return len(copies)


def _db_user(using="default"):
    with connections[using].cursor() as cursor:
        cursor.execute("SELECT session_user")
        return cursor.fetchone()[0][:64]


def reconcile(actor, note, app=RESTORE_APP):
    """Write the removed/assigned rows that make history agree with the roles held now.

    Used after a restore and by the repair command: any role held now with no open
    period gets an 'assigned', any open period no longer held gets a 'removed'.
    Returns (removed, assigned).
    """
    with transaction.atomic(using="default"):
        conn = connections["default"]
        if conn.vendor == "postgresql":
            # Hold off role writes while history and roles are read and compared;
            # a change landing between the two reads would otherwise be logged twice.
            with conn.cursor() as cursor:
                cursor.execute("LOCK TABLE globals_holdsdesignation IN SHARE MODE")
        return _reconcile_locked(actor, note, app)


def _reconcile_locked(actor, note, app):
    now = timezone.now()
    open_now = open_periods()
    held = {}
    for user_id, designation_id, working_id in GlobalsHoldsdesignation.objects.values_list(
            "user_id", "designation_id", "working_id"):
        held.setdefault((user_id, designation_id), working_id)
    db_user = _db_user()
    common = dict(changed_at=now, recorded_at=now, actor=actor or None, app=app, db_user=db_user, note=note)

    rows = []
    for key, start in open_now.items():
        if key not in held:
            rows.append(RoleHistory(action="removed", user_id=start.user_id, username=start.username,
                                    designation_id=start.designation_id, designation=start.designation,
                                    working_id=start.working_id, working_username=start.working_username,
                                    **common))
    removed = len(rows)

    missing = [key for key in held if key not in open_now]
    ids = {uid for key in missing for uid in (key[0], held[key]) if uid is not None}
    usernames = dict(AuthUser.objects.filter(id__in=ids).values_list("id", "username"))
    roles = dict(GlobalsDesignation.objects.filter(id__in={k[1] for k in missing}).values_list("id", "name"))
    for user_id, designation_id in missing:
        working_id = held[(user_id, designation_id)]
        rows.append(RoleHistory(action="assigned", user_id=user_id, username=usernames.get(user_id),
                                designation_id=designation_id, designation=roles.get(designation_id),
                                working_id=working_id, working_username=usernames.get(working_id), **common))
    RoleHistory.objects.bulk_create(rows, batch_size=1000)
    return removed, len(rows) - removed


def _restore_saved_history(actor, note, app):
    """Reinstall tracking, merge every saved copy back, then reconcile with the roles held now.

    Saved rows from any earlier restore whose merge never ran are merged too
    (duplicates are skipped), and they are deleted only after the merge commits.
    """
    try:
        has_saved = RoleHistoryRestoreBuffer.objects.exists()
    except Exception:
        # Tracking must come back even if system_db cannot be read.
        logger.exception("Role history: could not read the saved history")
        has_saved = False
    with transaction.atomic(using="default"):
        if has_saved:
            # The saved history is about to go back in: no fresh initial load.
            with connections["default"].cursor() as cursor:
                cursor.execute("SELECT set_config('fusion.skip_initial_load', 'on', true)")
        install()

    saved = list(RoleHistoryRestoreBuffer.objects.order_by("changed_at", "id"))
    with transaction.atomic(using="default"):
        present = {_merge_key(row) for row in RoleHistory.objects.all().iterator()}
        missing = []
        for row in saved:
            key = _merge_key(row)
            if key not in present:              # also skips copies saved by two restores
                present.add(key)
                missing.append(RoleHistory(**{f: getattr(row, f) for f in HISTORY_FIELDS}))
        RoleHistory.objects.bulk_create(missing, batch_size=1000)
        removed, assigned = reconcile(actor=actor, app=app, note=note)
    if saved:
        RoleHistoryRestoreBuffer.objects.filter(id__lte=max(row.id for row in saved)).delete()
    return {"merged": len(missing), "reconciled_removed": removed, "reconciled_assigned": assigned}


def after_restore(restore_id, operator, label):
    """Called by the Backup page after pg_restore, whatever its outcome."""
    return _restore_saved_history(actor=operator, note=f"restore {label}", app=RESTORE_APP)


def repair():
    """Reinstall tracking and bring history in line (management command role_history_repair)."""
    return _restore_saved_history(actor="command: role_history_repair", note="repair", app=REPAIR_APP)
