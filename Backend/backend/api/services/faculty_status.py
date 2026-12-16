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
from ..models.erp import Staff
from .archive import ACTIVE_STATUS, ServiceError, _is_archived

logger = logging.getLogger(__name__)

DEFAULT_STATUS = "IN_SERVICE"
# Faculty and non-teaching staff share the statuses, the login rule and the
# history table (keyed by username); only the profile table differs.
PROFILES = {"faculty": GlobalsFaculty, "staff": Staff}
NOUN = {"faculty": "faculty", "staff": "staff"}
OTHER = "OTHER"
KEEPS_LOGIN = frozenset({"IN_SERVICE", "ON_LIEN"})
# Temporary statuses: login is cut while they last, and the form may take a
# "Returns on" date, which schedules In Service for that day.
TEMPORARY = frozenset({"ON_DEPUTATION", "ON_SABBATICAL", "ON_STUDY_LEAVE", "ON_EOL", "ON_LONG_LEAVE", "SUSPENDED"})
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
        # The status says one thing and the account another: a change waiting
        # for the scheduler, or a status recorded before status decided login.
        "pending": bool(current and current.applied_at is None),
        "in_line": (status in KEEPS_LOGIN) == can_login if current else True,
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


def _kind(kind):
    kind = str(kind or "faculty").strip().lower()
    if kind not in PROFILES:
        raise _bad("Choose faculty or staff.")
    return kind


def list_faculty(kind="faculty"):
    kind = _kind(kind)
    faculty = list(PROFILES[kind].objects.select_related("id", "id__user", "id__department"))
    today = today_ist()
    grouped = changes_by_username([f.id.user.username for f in faculty])
    rows = [_row(f, grouped.get(f.id.user.username, []), today) for f in faculty]
    rows.sort(key=lambda r: (r["full_name"].lower(), r["username"]))
    return {"success": True, "results": rows, "count": len(rows), "options": status_options(),
            "temporary": sorted(TEMPORARY)}


def _find_faculty(username, kind="faculty"):
    """The faculty (or staff) record for ``username`` (any case), or a 404.
    With kind=None either kind is accepted (the nightly job)."""
    username = (username or "").strip()
    if not username:
        raise ServiceError({"success": False, "message": "Username is required."})
    user = AuthUser.objects.filter(username__iexact=username).first()
    extra = GlobalsExtrainfo.objects.filter(user=user).first() if user else None
    kinds = [kind] if kind else list(PROFILES)
    faculty = None
    for one in kinds if extra else []:
        faculty = PROFILES[one].objects.select_related("id", "id__user", "id__department").filter(id=extra).first()
        if faculty:
            break
    if not faculty:
        who = "faculty member" if kind == "faculty" else ("staff member" if kind == "staff" else "employee")
        raise ServiceError({"success": False, "message": f"No {who} found with username '{username}'."},
                           status=404)
    return faculty


def history(username, kind="faculty"):
    faculty = _find_faculty(username, _kind(kind))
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
        user_type="staff" if isinstance(faculty, Staff) else "faculty",
        action="restore" if keeps else "archive",
        previous_status=previous or "",
        new_status=target,
        performed_by=operator or "",
    )
    return True


def _bring_in_line(faculty, operator, today):
    """Apply the deciding due change and mark every due one applied.

    Returns (deciding change or None, whether the account changed)."""
    username = faculty.id.user.username
    deciding = _current(username, today)
    if deciding is None:
        return None, False
    changed = apply_login(faculty, deciding.status, operator)
    _due(today).filter(username=username, applied_at__isnull=True).update(applied_at=timezone.now())
    return deciding, changed


def _same(change, status, other_text, when):
    return change is not None and (change.status, change.other_text, change.effective_from) == (
        status, other_text, when)


def _identical_upcoming(username, status, other_text, when):
    return FacultyStatusChange.objects.filter(
        username=username, status=status, other_text=other_text, effective_from=when,
        cancelled_at__isnull=True, applied_at__isnull=True,
    ).exists()


# Outcomes of saving one change for one person.
SCHEDULED = "scheduled"    # dated after today: recorded, applied on its date
APPLIED = "applied"        # recorded and it decides now
OVERRIDDEN = "overridden"  # recorded, but a later-dated due change still decides
DUPLICATE = "duplicate"    # same as what already decides (or is already scheduled); nothing to do
FIXED = "fixed"            # same as what decides, but the account did not match: brought in line


RETURN_PREFIX = "Returns from "


def _cancel_returns(username, when, operator):
    """A new change replaces any scheduled return (from a temporary status)
    dated after it: a person put on deputation and then terminated must not
    get login back on the old return date."""
    FacultyStatusChange.objects.filter(
        username=username, remarks__startswith=RETURN_PREFIX, effective_from__gt=when,
        applied_at__isnull=True, cancelled_at__isnull=True,
    ).update(cancelled_at=timezone.now(), cancelled_by=operator or "")


def _save_one(faculty, status, other_text, when, remarks, operator, today):
    """Record one change for one person and apply it when due.

    A change counts as already there only when it equals the change that
    decides now (or, for a future date, an identical scheduled one); an older
    identical row that a newer change has replaced does not count, so a
    Retired, then Restore, then Retired again on the same day cuts login again.
    Returns (outcome, deciding change or None, account changed)."""
    username = faculty.id.user.username
    if when > today:
        if _identical_upcoming(username, status, other_text, when):
            return DUPLICATE, None, False
        _cancel_returns(username, when, operator)
        FacultyStatusChange.objects.create(
            username=username, status=status, other_text=other_text, effective_from=when,
            remarks=remarks, changed_by=operator or "",
        )
        return SCHEDULED, None, False
    if _same(_current(username, today), status, other_text, when):
        deciding, changed = _bring_in_line(faculty, operator, today)
        return (FIXED if changed else DUPLICATE), deciding, changed
    _cancel_returns(username, when, operator)
    change = FacultyStatusChange.objects.create(
        username=username, status=status, other_text=other_text, effective_from=when,
        remarks=remarks, changed_by=operator or "",
    )
    deciding, changed = _bring_in_line(faculty, operator, today)
    return (APPLIED if deciding.pk == change.pk else OVERRIDDEN), deciding, changed


def _login_after(faculty):
    user = faculty.id.user
    user.refresh_from_db(fields=["is_active"])
    return "kept" if user.is_active else "cut"


def _due_note(login, changed):
    if login == "cut":
        return " Login cut."
    return " Login back on." if changed else ""


def _scheduled_note(status, when, login_now):
    if status not in KEEPS_LOGIN:
        return f" Login will be cut on {_show(when)}."
    return f" Login back on from {_show(when)}." if login_now == "cut" else ""


def set_status(username, status, other_text, effective_from, remarks, operator, today=None,
               returns_on=None, kind="faculty"):
    kind = _kind(kind)
    status, other_text, when, remarks = _validate(status, other_text, effective_from, remarks)
    back = _returns_on(status, when, returns_on)
    today = today or today_ist()
    faculty = _find_faculty(username, kind)
    user = faculty.id.user

    with transaction.atomic(using="system_db"), transaction.atomic(using="default"):
        outcome, deciding, changed = _save_one(faculty, status, other_text, when, remarks, operator, today)
        if outcome == DUPLICATE:
            label = LABELS[status] if status != OTHER else other_text
            what = "already scheduled for" if when > today else "already"
            raise _bad(f"{user.username} is {what} {label} from {_show(when)}.")
        if back:
            _save_one(faculty, DEFAULT_STATUS, "", back, f"{RETURN_PREFIX}{LABELS[status]}", operator, today)

    login = _login_after(faculty)
    faculty.id.refresh_from_db()
    label = LABELS[status] if status != OTHER else other_text
    message = f"{_full_name(user)} marked {label} from {_show(when)}."
    if outcome == SCHEDULED:
        message += _scheduled_note(status, when, login)
        login = "kept" if status in KEEPS_LOGIN else "cut"
    else:
        if outcome == OVERRIDDEN:
            message += (f" Not applied: {_label(deciding)} from {_show(deciding.effective_from)}"
                        " is later and still decides.")
        message += _due_note(login, changed)
    if back:
        message += f" Back In Service on {_show(back)}."
    changes = list(FacultyStatusChange.objects.filter(username=user.username))
    return {
        "success": True,
        "message": message,
        "row": _row(faculty, changes, today),
        "scheduled": outcome == SCHEDULED,
        "login": login,
    }


def _returns_on(status, when, returns_on):
    """The validated return date for a temporary status, or None."""
    if not str(returns_on or "").strip():
        return None
    if status not in TEMPORARY:
        raise _bad("Returns on is only for a temporary status (deputation, leave, suspension).")
    try:
        back = datetime.date.fromisoformat(str(returns_on).strip())
    except ValueError:
        raise _bad("Returns on must be a date (YYYY-MM-DD).")
    if back <= when:
        raise _bad("Returns on must be after With effect from.")
    return back


def change_status(usernames, status, other_text, effective_from, remarks, operator, today=None,
                  returns_on=None, kind="faculty"):
    """Record one status for several faculty. Unknown or non-faculty usernames
    are reported in ``failed``; the rest are still changed. With ``returns_on``
    (temporary statuses only), In Service is also scheduled for that day."""
    kind = _kind(kind)
    noun = NOUN[kind]
    if not isinstance(usernames, (list, tuple)) or not usernames:
        raise _bad(f"No {noun} selected.")
    status, other_text, when, remarks = _validate(status, other_text, effective_from, remarks)
    back = _returns_on(status, when, returns_on)
    today = today or today_ist()

    processed, failed, logins, overridden, turned_on = [], [], [], 0, 0
    with transaction.atomic(using="system_db"), transaction.atomic(using="default"):
        for uname in usernames:
            try:
                faculty = _find_faculty(uname if isinstance(uname, str) else "", kind)
            except ServiceError:
                failed.append(str(uname))
                continue
            canonical = faculty.id.user.username
            if canonical in processed:
                continue
            outcome, _deciding, changed = _save_one(faculty, status, other_text, when, remarks, operator, today)
            if back:
                _save_one(faculty, DEFAULT_STATUS, "", back, f"{RETURN_PREFIX}{LABELS[status]}", operator, today)
            login = _login_after(faculty)
            logins.append(login)
            overridden += outcome == OVERRIDDEN
            turned_on += changed and login == "kept"
            processed.append(canonical)

    label = LABELS[status] if status != OTHER else other_text
    message = f"{len(processed)} {noun} marked {label} from {_show(when)}."
    cut = logins.count("cut")
    if when > today:
        message += _scheduled_note(status, when, "cut" if cut else "kept")
        login = "kept" if status in KEEPS_LOGIN else "cut"
    else:
        if overridden:
            message += f" {overridden} not applied: a later status still decides."
        if processed and cut == len(processed):
            message += " Login cut."
        elif cut:
            message += f" Login cut for {cut}, on for {len(processed) - cut}."
        elif turned_on:
            message += " Login back on."
        login = "cut" if processed and cut == len(processed) else ("kept" if not cut else "mixed")
    if back:
        message += f" Back In Service on {_show(back)}."
    if failed:
        message += f" {len(failed)} not found or not {noun}."
    return {
        "success": True,
        "message": message,
        "processed": processed,
        "failed": failed,
        "scheduled": when > today,
        "login": login,
    }


def restore(usernames, operator, today=None, kind="faculty"):
    """In Service from today: login back on."""
    today = today or today_ist()
    noun = NOUN[_kind(kind)]
    result = change_status(usernames, DEFAULT_STATUS, "", today.isoformat(), "Restored", operator, today,
                           kind=kind)
    message = f"{len(result['processed'])} {noun} restored: In Service, login back on."
    if result["failed"]:
        message += f" {len(result['failed'])} not found or not {noun}."
    result["message"] = message
    return result


def cancel_upcoming(change_id, operator, today=None, kind="faculty"):
    """Cancel a change whose date has not come yet. It stays in the history.
    The change must belong to a person of ``kind`` (faculty or staff)."""
    kind = _kind(kind)
    today = today or today_ist()
    try:
        change_id = int(change_id)
    except (TypeError, ValueError):
        raise _bad("Choose a change to cancel.")
    change = FacultyStatusChange.objects.filter(pk=change_id).first()
    if change is None:
        raise ServiceError({"success": False, "message": "No such status change."}, status=404)
    _find_faculty(change.username, kind)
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
                faculty = _find_faculty(username, kind=None)
                deciding = _current(username, today)
                if apply_login(faculty, deciding.status, operator):
                    changed += 1
                _due(today).filter(username=username, applied_at__isnull=True).update(applied_at=timezone.now())
        except Exception:
            logger.exception("Faculty status: could not apply the due change for %s", username)
    return changed
