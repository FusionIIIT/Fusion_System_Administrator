"""Queries for the User activity tab: actions, a person's card, data changes, record history."""
from django.db.models import Count, Q

from ..models import AuditChange, UserAction
from ..models.erp import AuthUser, GlobalsExtrainfo, GlobalsHoldsdesignation, StudentGrade
from .actions import KIND_ACTIONS, MODULES, SYSTEM_ADMIN, describe, module_of
from .audit_source import audit_health  # noqa: F401  (re-exported for the view)
from .queries import BadParams, _values, any_of

DB = "system_db"
KINDS = ("login", "login_failed", "logout", "write")
RESULTS = ("ok", "refused", "error")
USER_TYPES = ("student", "faculty", "staff")
SOURCES = ("website", "sysadmin", "script", "outside")
NAME_SEARCH_CAP = 500

USER_COLUMNS = ["ts", "app", "user", "name", "user_type", "role", "role_verified", "kind", "module",
                "action", "subject", "status", "result", "ip", "request_id", "changes_count"]
CHANGE_COLUMNS = ["ts", "tbl", "label", "op", "record_pk", "record", "changes_text", "actor", "role",
                  "source", "source_text", "db_user", "client_addr", "request_id"]

# Readable names for the main tables: (record label, {column: label}).
LABELS = {
    "examination_student_grades": ("Grade", {"grade": "Grade", "course_id_id": "Course", "roll_no": "Roll no.",
                                             "semester": "Semester", "year": "Year", "verified": "Verified"}),
    "academic_procedures_course_registration": ("Course registration", {
        "course_id_id": "Course", "student_id_id": "Student", "semester_id_id": "Semester",
        "registration_type": "Registration type"}),
    "globals_holdsdesignation": ("Role", {"designation_id": "Role", "user_id": "Holder", "working_id": "Working"}),
    "auth_user": ("User account", {"first_name": "First name", "last_name": "Last name", "email": "Email",
                                   "is_active": "Can log in", "password": "Password"}),
    "globals_extrainfo": ("Profile", {"user_status": "Status", "phone_no": "Phone", "address": "Address",
                                      "user_type": "User type", "department_id": "Department"}),
}


# --- shared -----------------------------------------------------------------
def _result_q(result):
    if result == "ok":
        return Q(kind__in=("login", "logout")) | Q(kind="write", status__lt=400)
    if result == "refused":
        return Q(kind="login_failed") | Q(kind="write", status__gte=400, status__lt=500)
    return Q(kind="write", status__gte=500)


def _result(row):
    if row.kind == "login_failed":
        return "refused"
    if row.kind != "write" or row.status is None:
        return "ok"
    return "ok" if row.status < 400 else ("refused" if row.status < 500 else "error")


def _module_q(module):
    if module == SYSTEM_ADMIN:
        return Q(app="sysadmin")
    prefixes = [seg for seg, name in MODULES.items() if name == module and seg]
    if not prefixes:
        segment = module.lower().replace(" ", "_")
        prefixes = [segment]
    q = Q()
    for seg in prefixes:
        q |= Q(path__startswith=f"/{seg}/")
    return Q(app="fusion") & q


def _people(usernames):
    """username -> (full name, user_type) from the ERP."""
    names = {}
    users = AuthUser.objects.filter(username__in=set(usernames)).values_list("id", "username", "first_name",
                                                                             "last_name")
    by_id = {}
    for uid, username, first, last in users:
        names[username] = [f"{first} {last}".strip(), ""]
        by_id[uid] = username
    for uid, user_type in GlobalsExtrainfo.objects.filter(user_id__in=by_id).values_list("user_id", "user_type"):
        names[by_id[uid]][1] = user_type or ""
    return {u: tuple(v) for u, v in names.items()}


def _usernames_of_type(user_type):
    return list(AuthUser.objects.filter(
        id__in=GlobalsExtrainfo.objects.filter(user_type=user_type).values("user_id"))
        .values_list("username", flat=True))


# --- User activity ----------------------------------------------------------
def actions(f, params):
    qs = UserAction.objects.using(DB).filter(ts__gte=f.frm, ts__lt=f.to, app__in=f.apps)
    if f.user:
        qs = qs.filter(any_of("user", f.user, "iexact"))
    if f.ip:
        qs = qs.filter(ip__in=f.ip)
    roles = _values(params.get("role"))
    if roles:
        qs = qs.filter(role__in=roles)
    kind = (params.get("kind") or "").strip()
    if kind:
        if kind not in KINDS:
            raise BadParams("What must be login, login_failed, logout or write.")
        qs = qs.filter(kind=kind)
    result = (params.get("result") or "").strip()
    if result:
        if result not in RESULTS:
            raise BadParams("Result must be ok, refused or error.")
        qs = qs.filter(_result_q(result))
    user_type = (params.get("user_type") or "").strip()
    if user_type:
        if user_type not in USER_TYPES:
            raise BadParams("Type must be student, faculty or staff.")
        qs = qs.filter(user__in=_usernames_of_type(user_type))
    module = (params.get("module") or "").strip()
    if module:
        qs = qs.filter(_module_q(module))
    if f.q:
        named = list(AuthUser.objects.filter(Q(first_name__icontains=f.q) | Q(last_name__icontains=f.q))
                     .values_list("username", flat=True)[:NAME_SEARCH_CAP])
        qs = qs.filter(Q(user__icontains=f.q) | Q(role__icontains=f.q) | Q(path__icontains=f.q)
                       | Q(user__in=named))
    return qs


def action_rows(rows):
    """UserAction rows -> dicts, with names, descriptions and change counts (one lookup each)."""
    rows = list(rows)
    people = _people(r.user for r in rows if r.user)
    request_ids = [r.request_id for r in rows if r.request_id]
    counts = dict(AuditChange.objects.using(DB).filter(request_id__in=request_ids)
                  .values_list("request_id").annotate(n=Count("id")).values_list("request_id", "n"))
    out = []
    for r in rows:
        name, user_type = people.get(r.user, ("", ""))
        if r.kind in KIND_ACTIONS:
            desc = {"module": "Account" if r.app == "fusion" else SYSTEM_ADMIN,
                    "action": KIND_ACTIONS[r.kind], "subject": ""}
        else:
            desc = describe(r.method, r.path, r.app)
        out.append({"id": r.id, "ts": r.ts.isoformat(), "app": r.app, "user": r.user, "name": name,
                    "user_type": user_type, "role": r.role, "role_verified": r.role_verified,
                    "kind": r.kind, **desc, "method": r.method, "path": r.path, "status": r.status, "result": _result(r), "ip": r.ip,
                    "request_id": r.request_id, "changes_count": counts.get(r.request_id, 0) if r.request_id else 0})
    return out


def action_summary(qs):
    return {
        "active_users": qs.exclude(user="").values("user").distinct().count(),
        "logins": qs.filter(kind="login").count(),
        "changes": qs.filter(kind="write").count(),
        "refused": qs.filter(_result_q("refused")).count(),
    }


def person(f, username):
    if not username:
        raise BadParams("Choose a person.")
    qs = UserAction.objects.using(DB).filter(ts__gte=f.frm, ts__lt=f.to, user__iexact=username)
    name, user_type = _people([username]).get(username, ("", ""))
    held = []
    account = AuthUser.objects.filter(username__iexact=username).first()
    if account:
        held = sorted(GlobalsHoldsdesignation.objects.filter(working_id=account.id)
                      .values_list("designation__name", flat=True))
    last_login = qs.filter(kind="login").order_by("-ts").values_list("ts", flat=True).first()
    ips = [{"ip": ip, "count": n} for ip, n in
           qs.exclude(ip="").values_list("ip").annotate(n=Count("id")).order_by("-n", "ip").values_list("ip", "n")[:10]]
    by_role = [{"role": role, "count": n} for role, n in
               qs.filter(kind="write").exclude(role="").values_list("role").annotate(n=Count("id"))
               .order_by("-n", "role").values_list("role", "n")]
    return {
        "user": username, "name": name, "user_type": user_type, "roles_held": held,
        "last_login": last_login.isoformat() if last_login else None, "ips": ips,
        "counts": {"logins": qs.filter(kind="login").count(), "failed_logins": qs.filter(kind="login_failed").count(),
                   "writes": qs.filter(kind="write").count(),
                   "refused": qs.filter(kind="write", status__gte=400, status__lt=500).count()},
        "by_role": by_role,
    }


# --- Data changes -----------------------------------------------------------
def source_of(app):
    if app == "fusion_web":
        return "website"
    if app == "fusion_sysadmin":
        return "sysadmin"
    if (app or "").startswith("fusion_cmd:"):
        return "script"
    return "outside"


def _source_q(source):
    if source == "website":
        return Q(app="fusion_web")
    if source == "sysadmin":
        return Q(app="fusion_sysadmin")
    if source == "script":
        return Q(app__startswith="fusion_cmd:")
    return ~Q(app="fusion_web") & ~Q(app="fusion_sysadmin") & ~Q(app__startswith="fusion_cmd:")


def source_text(row):
    source = source_of(row.app)
    if source == "website":
        return f"Website: {row.actor or 'unknown'} as {row.role or '—'}"
    if source == "sysadmin":
        return f"System Admin: {row.actor or 'unknown'}"
    if source == "script":
        return f"Script: manage.py {row.app[len('fusion_cmd:'):]}"
    where = f" from {row.client_addr}" if row.client_addr else ""
    return f"Outside the website: {row.app or 'unknown program'} as {row.db_user or 'unknown'}{where}"


def changes(f, params):
    qs = AuditChange.objects.using(DB).filter(at__gte=f.frm, at__lt=f.to)
    for param, field in (("tbl", "tbl"), ("pk", "record_pk"), ("request_id", "request_id"),
                         ("db_user", "db_user")):
        value = (params.get(param) or "").strip()
        if value:
            qs = qs.filter(**{field: value})
    actors = _values(params.get("actor"))
    if actors:
        qs = qs.filter(actor__in=actors)
    source = (params.get("source") or "").strip()
    if source:
        if source not in SOURCES:
            raise BadParams("Source must be website, sysadmin, script or outside.")
        qs = qs.filter(_source_q(source))
    if f.q:
        qs = qs.filter(Q(tbl__icontains=f.q) | Q(actor__icontains=f.q) | Q(record_pk=f.q))
    return qs


def record_history(params):
    tbl, pk = (params.get("tbl") or "").strip(), (params.get("pk") or "").strip()
    if not tbl or not pk:
        raise BadParams("Choose a record (table and id).")
    return AuditChange.objects.using(DB).filter(tbl=tbl, record_pk=pk).order_by("at", "id")


def audit_value(value):
    """A stored value in words, the same way the page shows it (sensitive columns arrive masked)."""
    if value is None:
        return "empty"
    if value == "***":
        return "hidden"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict):
        if "last4" in value:
            return f"••••{value['last4']}"
        if value.get("changed"):
            return f"file changed ({value.get('bytes', 0)} bytes)"
        if value.get("truncated"):
            return f"long text changed ({value.get('bytes', 0)} chars)"
    text = str(value)
    return text if text else "empty"


def _side(change, i):
    return change[i] if isinstance(change, list) and len(change) == 2 else None


def _records(rows):
    """(tbl, record_pk) -> a readable name: roll number, course code, username."""
    out = {}
    grade_ids = [r.record_pk for r in rows if r.tbl == "examination_student_grades" and (r.record_pk or "").isdigit()]
    for gid, roll, code in StudentGrade.objects.filter(id__in=grade_ids).values_list("id", "roll_no", "course_id__code"):
        out[("examination_student_grades", str(gid))] = f"{roll} · {code}"
    user_ids = [r.record_pk for r in rows if r.tbl == "auth_user" and (r.record_pk or "").isdigit()]
    for uid, username in AuthUser.objects.filter(id__in=user_ids).values_list("id", "username"):
        out[("auth_user", str(uid))] = username
    for r in rows:  # deleted rows: the old values are in the change itself
        key = (r.tbl, r.record_pk)
        if key not in out and isinstance(r.changes, dict):
            for col in ("roll_no", "username", "code", "id"):
                old = _side(r.changes.get(col), 0) or _side(r.changes.get(col), 1)
                if old not in (None, ""):
                    out[key] = str(old)
                    break
    return out


def change_rows(rows):
    rows = list(rows)
    records = _records(rows)
    out = []
    for r in rows:
        label, columns = LABELS.get(r.tbl, (r.tbl, {}))
        fields = [{"field": col, "label": columns.get(col, col), "old": _side(v, 0), "new": _side(v, 1)}
                  for col, v in sorted((r.changes or {}).items())]
        out.append({
            "id": r.id, "ts": r.at.isoformat(), "tbl": r.tbl, "label": label, "op": r.op, "record_pk": r.record_pk,
            "record": records.get((r.tbl, r.record_pk), r.record_pk or ""), "changes": fields,
            "changes_text": "; ".join(f"{c['label']}: {audit_value(c['old'])} → {audit_value(c['new'])}" for c in fields),
            "actor": r.actor or "", "role": r.role or "", "role_verified": r.role_verified,
            "source": source_of(r.app), "source_text": source_text(r), "db_user": r.db_user,
            "client_addr": r.client_addr or "", "request_id": r.request_id or "",
        })
    return out


__all__ = ["actions", "action_rows", "action_summary", "person", "changes", "change_rows", "record_history",
           "module_of", "USER_COLUMNS", "CHANGE_COLUMNS"]
