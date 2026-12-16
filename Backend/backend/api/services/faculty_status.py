"""Faculty service status (in service, on lien, on deputation, ...).

Kept in system_db, and it decides login: only In Service and On Lien keep it,
every other status cuts it (``auth_user.is_active`` and
``globals_extrainfo.user_status`` in the ERP). A change dated today or earlier
is applied when it is saved; a later one is applied on its date by the
scheduler (``apply_due``). The current status is the latest due, uncancelled
change by effective date.
"""
import datetime
import logging

from django.db import transaction
from django.utils import timezone

from ..models import STATUS_CHOICES, ArchiveLog, AuthUser, FacultyStatusChange, GlobalsExtrainfo, GlobalsFaculty
from .archive import ACTIVE_STATUS, ServiceError, _is_archived

logger = logging.getLogger(__name__)

DEFAULT_STATUS = "IN_SERVICE"
OTHER = "OTHER"
KEEPS_LOGIN = frozenset({"IN_SERVICE", "ON_LIEN"})
NOT_RECORDED = "NOT_RECORDED"
CUT_STATUS = "ARCHIVED"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
LABELS = dict(STATUS_CHOICES)
OTHER_TEXT_MAX = FacultyStatusChange._meta.get_field("other_text").max_length
REMARKS_MAX = FacultyStatusChange._meta.get_field("remarks").max_length


def today_ist(now=None):
    """Today's date in India, whatever the server's clock zone."""
    return (now or timezone.now()).astimezone(IST).date()


def _show(day):
    return day.strftime("%d-%m-%Y")


def status_options():
    return [{"value": code, "label": label} for code, label in STATUS_CHOICES]


def _label(change):
    if change.status == OTHER and change.other_text:
        return change.other_text
    return LABELS.get(change.status, change.status)


def _full_name(user):
    return f"{user.first_name} {user.last_name}".strip() or user.username


def _newest_key(change):
    return (change.effective_from, change.created_at, change.id)


def status_fields(user, extra, changes, today):
    """Status, login and the next upcoming change for one faculty member.

    ``changes`` are all of that person's recorded changes, any order."""
    live = [c for c in changes if c.cancelled_at is None]
    due = [c for c in live if c.effective_from <= today]
    ahead = [c for c in live if c.effective_from > today and c.applied_at is None]
    current = max(due, key=_newest_key) if due else None
    upcoming = min(ahead, key=_newest_key) if ahead else None
    can_login = not _is_archived(user, extra)
    if current:
        status, label = current.status, _label(current)
    elif can_login:
        status, label = DEFAULT_STATUS, LABELS[DEFAULT_STATUS]
    else:
        status, label = NOT_RECORDED, "Status not recorded"
    return {
        "status": status,
        "status_label": label,
        "other_text": current.other_text if current else "",
        "effective_from": current.effective_from.isoformat() if current else None,
        "changed_by": current.changed_by if current else "",
        "changed_at": current.created_at.isoformat() if current else None,
        "upcoming": {
            "id": upcoming.id,
            "status": upcoming.status,
            "status_label": _label(upcoming),
            "effective_from": upcoming.effective_from.isoformat(),
        } if upcoming else None,
        "can_login": can_login,
        "erp_status": extra.user_status or "",
    }


def changes_by_username(usernames):
    grouped = {}
    for change in FacultyStatusChange.objects.filter(username__in=usernames):
        grouped.setdefault(change.username, []).append(change)
    return grouped


def _row(faculty, changes, today):
    extra = faculty.id
    user = extra.user
    row = {
        "username": user.username,
        "full_name": _full_name(user),
        "department": extra.department.name if extra.department else "",
    }
    row.update(status_fields(user, extra, changes, today))
    return row


def _change_row(change):
    return {
        "id": change.id,
        "status": change.status,
        "status_label": _label(change),
        "other_text": change.other_text,
        "effective_from": change.effective_from.isoformat(),
        "remarks": change.remarks,
        "changed_by": change.changed_by,
        "changed_at": change.created_at.isoformat(),
        "cancelled": change.cancelled_at is not None,
    }


def _due(today):
    return FacultyStatusChange.objects.filter(cancelled_at__isnull=True, effective_from__lte=today)


_NEWEST = ("-effective_from", "-created_at", "-id")


def _current(username, today):
    return _due(today).filter(username=username).order_by(*_NEWEST).first()


def list_faculty():
    faculty = list(GlobalsFaculty.objects.select_related("id", "id__user", "id__department"))
    today = today_ist()
    grouped = changes_by_username([f.id.user.username for f in faculty])
    rows = [_row(f, grouped.get(f.id.user.username, []), today) for f in faculty]
    rows.sort(key=lambda r: (r["full_name"].lower(), r["username"]))
    return {"success": True, "results": rows, "count": len(rows), "options": status_options()}


def _find_faculty(username):
    """The faculty record for ``username`` (any case), or a 404."""
    username = (username or "").strip()
    if not username:
        raise ServiceError({"success": False, "message": "Username is required."})
    user = AuthUser.objects.filter(username__iexact=username).first()
    extra = GlobalsExtrainfo.objects.filter(user=user).first() if user else None
    faculty = (
        GlobalsFaculty.objects.select_related("id", "id__user", "id__department").filter(id=extra).first()
        if extra else None
    )
    if not faculty:
        raise ServiceError({"success": False, "message": f"No faculty member found with username '{username}'."},
                           status=404)
    return faculty


def history(username):
    faculty = _find_faculty(username)
    canonical = faculty.id.user.username
    changes = FacultyStatusChange.objects.filter(username=canonical).order_by("-created_at", "-id")
    return {"success": True, "username": canonical, "results": [_change_row(c) for c in changes]}


def _bad(message):
    return ServiceError({"success": False, "message": message})


def _parse_date(value):
    try:
        return datetime.date.fromisoformat(str(value or "").strip())
    except ValueError:
        raise _bad("With effect from must be a date (YYYY-MM-DD).")


def _validate(status, other_text, effective_from, remarks):
    status = (status or "").strip().upper()
    if status not in LABELS:
        raise _bad("Choose a status from the list.")
    other_text = (other_text or "").strip() if status == OTHER else ""
    if status == OTHER and not other_text:
        raise _bad("Specify the status when choosing Other.")
    if len(other_text) > OTHER_TEXT_MAX:
        raise _bad(f"Specify must be at most {OTHER_TEXT_MAX} characters.")
    remarks = (remarks or "").strip()
    if len(remarks) > REMARKS_MAX:
        raise _bad(f"Remarks must be at most {REMARKS_MAX} characters.")
    return status, other_text, _parse_date(effective_from), remarks


def apply_login(faculty, status, operator):
    """Bring the ERP account in line with ``status``. False when it already was."""
    extra = faculty.id
    user = extra.user
    keeps = status in KEEPS_LOGIN
    target = ACTIVE_STATUS if keeps else CUT_STATUS
    if user.is_active == keeps and extra.user_status == target:
        return False
    previous = extra.user_status
    extra.user_status = target
    extra.save(update_fields=["user_status"])
    user.is_active = keeps
    user.save(update_fields=["is_active"])
    ArchiveLog.objects.create(
        username=user.username,
        user_type="faculty",
        action="restore" if keeps else "archive",
        previous_status=previous or "",
        new_status=target,
        performed_by=operator or "",
    )
    return True


def _bring_in_line(faculty, operator, today):
    """Apply the deciding due change and mark every due one applied.

    Returns the deciding change, or None when nothing is due."""
    username = faculty.id.user.username
    deciding = _current(username, today)
    if deciding is None:
        return None
    apply_login(faculty, deciding.status, operator)
    _due(today).filter(username=username, applied_at__isnull=True).update(applied_at=timezone.now())
    return deciding


def _identical(username, status, other_text, when):
    return FacultyStatusChange.objects.filter(
        username=username, status=status, other_text=other_text, effective_from=when, cancelled_at__isnull=True,
    ).first()


def _record(faculty, status, other_text, when, remarks, operator, today):
    """Save one change and, when its date has come, apply it. Returns (change, deciding)."""
    username = faculty.id.user.username
    change = FacultyStatusChange.objects.create(
        username=username, status=status, other_text=other_text, effective_from=when,
        remarks=remarks, changed_by=operator or "",
    )
    deciding = _bring_in_line(faculty, operator, today) if when <= today else None
    return change, deciding


def _login_note(status, when, today):
    if status in KEEPS_LOGIN:
        return ""
    return f" Login will be cut on {_show(when)}." if when > today else " Login cut."


def set_status(username, status, other_text, effective_from, remarks, operator, today=None):
    status, other_text, when, remarks = _validate(status, other_text, effective_from, remarks)
    today = today or today_ist()
    faculty = _find_faculty(username)
    user = faculty.id.user

    existing = _identical(user.username, status, other_text, when)
    if existing:
        raise _bad(f"{user.username} is already {_label(existing)} from {_show(when)}.")

    with transaction.atomic(using="system_db"), transaction.atomic(using="default"):
        change, deciding = _record(faculty, status, other_text, when, remarks, operator, today)
    user.refresh_from_db()
    faculty.id.refresh_from_db()
    deciding_status = (deciding or change).status
    changes = list(FacultyStatusChange.objects.filter(username=user.username))
    return {
        "success": True,
        "message": f"{_full_name(user)} marked {_label(change)} from {_show(when)}."
        + _login_note(change.status, when, today),
        "row": _row(faculty, changes, today),
        "scheduled": when > today,
        "login": "kept" if deciding_status in KEEPS_LOGIN else "cut",
    }


def change_status(usernames, status, other_text, effective_from, remarks, operator, today=None):
    """Record one status for several faculty. Unknown or non-faculty usernames
    are reported in ``failed``; the rest are still changed."""
    if not usernames:
        raise _bad("No faculty selected.")
    status, other_text, when, remarks = _validate(status, other_text, effective_from, remarks)
    today = today or today_ist()

    processed, failed = [], []
    with transaction.atomic(using="system_db"), transaction.atomic(using="default"):
        for uname in usernames:
            try:
                faculty = _find_faculty(uname)
            except ServiceError:
                failed.append(uname)
                continue
            canonical = faculty.id.user.username
            if canonical in processed:
                continue
            if _identical(canonical, status, other_text, when):
                # Already recorded: no second row, but make sure the account matches.
                if when <= today:
                    _bring_in_line(faculty, operator, today)
            else:
                _record(faculty, status, other_text, when, remarks, operator, today)
            processed.append(canonical)

    label = LABELS[status] if status != OTHER else other_text
    message = f"{len(processed)} faculty marked {label} from {_show(when)}." + _login_note(status, when, today)
    if failed:
        message += f" {len(failed)} not found or not faculty."
    return {
        "success": True,
        "message": message,
        "processed": processed,
        "failed": failed,
        "scheduled": when > today,
        "login": "kept" if status in KEEPS_LOGIN else "cut",
    }


def restore(usernames, operator, today=None):
    """In Service from today: login back on."""
    today = today or today_ist()
    result = change_status(usernames, DEFAULT_STATUS, "", today.isoformat(), "Restored", operator, today)
    message = f"{len(result['processed'])} faculty restored: In Service, login back on."
    if result["failed"]:
        message += f" {len(result['failed'])} not found or not faculty."
    result["message"] = message
    return result


def cancel_upcoming(change_id, operator, today=None):
    """Cancel a change whose date has not come yet. It stays in the history."""
    today = today or today_ist()
    try:
        change_id = int(change_id)
    except (TypeError, ValueError):
        raise _bad("Choose a change to cancel.")
    change = FacultyStatusChange.objects.filter(pk=change_id).first()
    if change is None:
        raise ServiceError({"success": False, "message": "No such status change."}, status=404)
    if change.applied_at or change.cancelled_at or change.effective_from <= today:
        raise _bad("Only an upcoming change can be cancelled.")
    change.cancelled_at = timezone.now()
    change.cancelled_by = operator or ""
    change.save(update_fields=["cancelled_at", "cancelled_by"])
    return {
        "success": True,
        "message": f"Cancelled: {change.username} {_label(change)} from {_show(change.effective_from)}.",
    }


def apply_due(today=None, operator="scheduler"):
    """Apply every change whose date has come and that is not applied yet.

    One faculty member's failure is logged and skipped; their changes stay
    unapplied for the next run. Returns the number of accounts changed."""
    today = today or today_ist()
    pending = (_due(today).filter(applied_at__isnull=True)
               .values_list("username", flat=True).distinct().order_by("username"))
    changed = 0
    for username in list(pending):
        try:
            with transaction.atomic(using="system_db"), transaction.atomic(using="default"):
                faculty = _find_faculty(username)
                deciding = _current(username, today)
                if apply_login(faculty, deciding.status, operator):
                    changed += 1
                _due(today).filter(username=username, applied_at__isnull=True).update(applied_at=timezone.now())
        except Exception:
            logger.exception("Faculty status: could not apply the due change for %s", username)
    return changed
