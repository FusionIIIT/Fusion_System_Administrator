"""Faculty service status (in service, on lien, on deputation, ...).

A record only, kept in system_db. Nothing here writes to the ERP account:
login, user_status and roles stay as they are. Archive Faculty is still the
way to cut someone's access.
"""
import datetime

from ..models import STATUS_CHOICES, AuthUser, FacultyStatusChange, GlobalsExtrainfo, GlobalsFaculty
from .archive import ServiceError, _is_archived, _status_filter

DEFAULT_STATUS = "IN_SERVICE"
OTHER = "OTHER"
LABELS = dict(STATUS_CHOICES)
OTHER_TEXT_MAX = FacultyStatusChange._meta.get_field("other_text").max_length
REMARKS_MAX = FacultyStatusChange._meta.get_field("remarks").max_length


def status_options():
    return [{"value": code, "label": label} for code, label in STATUS_CHOICES]


def _label(change):
    if change.status == OTHER and change.other_text:
        return change.other_text
    return LABELS.get(change.status, change.status)


def _full_name(user):
    return f"{user.first_name} {user.last_name}".strip() or user.username


def _row(faculty, change):
    extra = faculty.id
    user = extra.user
    return {
        "username": user.username,
        "full_name": _full_name(user),
        "department": extra.department.name if extra.department else "",
        "status": change.status if change else DEFAULT_STATUS,
        "status_label": _label(change) if change else LABELS[DEFAULT_STATUS],
        "other_text": change.other_text if change else "",
        "effective_from": change.effective_from.isoformat() if change else None,
        "changed_by": change.changed_by if change else "",
        "changed_at": change.created_at.isoformat() if change else None,
    }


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
    }


def _latest_by_username(usernames):
    latest = {}
    for change in FacultyStatusChange.objects.filter(username__in=usernames).order_by("-created_at", "-id"):
        latest.setdefault(change.username, change)
    return latest


def _current(username):
    return FacultyStatusChange.objects.filter(username=username).order_by("-created_at", "-id").first()


def list_faculty():
    faculty = list(
        GlobalsFaculty.objects.select_related("id", "id__user", "id__department")
        .filter(_status_filter(False))
    )
    latest = _latest_by_username([f.id.user.username for f in faculty])
    rows = [_row(f, latest.get(f.id.user.username)) for f in faculty]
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


def set_status(username, status, other_text, effective_from, remarks, operator):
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
    when = _parse_date(effective_from)

    faculty = _find_faculty(username)
    user = faculty.id.user
    if _is_archived(user, faculty.id):
        raise _bad(f"{user.username} is archived; restore them before recording a status.")

    current = _current(user.username)
    if current and (current.status, current.other_text, current.effective_from) == (status, other_text, when):
        raise _bad(f"{user.username} is already {_label(current)} from {when.strftime('%d-%m-%Y')}.")

    change = FacultyStatusChange.objects.create(
        username=user.username,
        status=status,
        other_text=other_text,
        effective_from=when,
        remarks=remarks,
        changed_by=operator or "",
    )
    return {
        "success": True,
        "message": f"{_full_name(user)} marked {_label(change)} from {when.strftime('%d-%m-%Y')}.",
        "row": _row(faculty, change),
    }
