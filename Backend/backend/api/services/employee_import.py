"""Bring Fusion's faculty and staff in line with the institute's employee lists.

``run(rows, apply, operator, today)`` first plans every row without writing
anything: who the row is in Fusion (matched by PF No., then email, then the
username in the email, then the exact name), which fields change, which
designation and status apply, or why the row is skipped. With ``apply`` the
plans are then written, one transaction per person. No email is ever sent.

Rules (institute lists of 16-12-2026):
- Names in Fusion are never overwritten (they feed certificates); a different
  name is only reported.
- An @iiitdmj.ac.in email in Fusion is never replaced by a personal one.
- A missing person is created only with an @iiitdmj.ac.in email (the username is
  its local part), with an unusable password: set one with Reset Password.
- The status is recorded as a change dated the run day, so login follows the
  status rule; a status equal to the current one is skipped.
"""
import datetime
import re
from dataclasses import dataclass, field

from django.contrib.auth.hashers import make_password
from django.db import router, transaction
from django.utils import timezone

from ..models import FacultyStatusChange
from ..models.erp import (AuthUser, GlobalsDepartmentinfo, GlobalsDesignation, GlobalsExtrainfo,
                          GlobalsFaculty, GlobalsHoldsdesignation, GlobalsModuleaccess, Staff)
from . import faculty_status
from .role_history import acting_as

INSTITUTE_DOMAIN = "@iiitdmj.ac.in"
KINDS = ("faculty", "staff")
PROFILE = {"faculty": GlobalsFaculty, "staff": Staff}
FACULTY_BASICS = ("Professor", "Associate Professor", "Assistant Professor")
# Sheet spellings to Fusion department names, tried in order.
DEPARTMENT_ALIASES = {
    "cse": ["CSE"],
    "ece": ["ECE"],
    "me": ["ME"],
    "design": ["Design"],
    "natural science": ["Natural Science", "Natural Sciences", "NS"],
    "natural sciences": ["Natural Science", "Natural Sciences", "NS"],
    "libral arts": ["Liberal Arts", "LA", "Libral Arts"],
    "liberal arts": ["Liberal Arts", "LA", "Libral Arts"],
}
# Sheet title to Fusion's stored title (Fusion stores "Professor" for Prof.).
TITLES = {"prof.": "Professor", "dr.": "Dr.", "mr.": "Mr.", "mrs.": "Mrs.", "ms.": "Ms.",
          "shri": "Mr.", "smt.": "Mrs."}
TITLE_SEX = {"Mr.": "M", "Mrs.": "F", "Ms.": "F"}
MAX_USERNAME = 20  # ExtraInfo.id in Fusion


def note_for(today):
    return f"Institute employee list {today.strftime('%d-%m-%Y')}"


@dataclass
class Plan:
    row: dict
    kind: str
    status: str = ""                                    # normalised code, "" = no status in the list
    user: object = None
    match_by: str = ""
    create: bool = False
    problem: str = ""
    extra_updates: dict = field(default_factory=dict)   # field -> (old, new)
    user_updates: dict = field(default_factory=dict)    # field -> (old, new)
    designation: tuple = None                           # (old name or "", new name)
    add_profile: bool = False
    status_change: tuple = None                         # (current, new)
    notes: list = field(default_factory=list)

    @property
    def label(self):
        return f"PF {self.row.get('pf_no') or '?'} {self.row.get('name', '').strip()}"


# -- small parsers --------------------------------------------------------------
def _norm_name(name):
    words = re.sub(r"[.\s]+", " ", (name or "").lower()).split()
    return " ".join(w for w in words if w not in ("dr", "prof", "mr", "mrs", "ms", "shri", "smt"))


def _phone(value):
    digits = re.sub(r"\D", "", value or "")
    return int(digits[-10:]) if len(digits) >= 10 else None


def _department(name):
    if not name.strip():
        return None
    for candidate in DEPARTMENT_ALIASES.get(name.strip().lower(), [name.strip()]):
        found = GlobalsDepartmentinfo.objects.filter(name__iexact=candidate).first()
        if found:
            return found
    return None


def _designation_name(row, kind):
    name = row["designation"].strip()
    if kind == "faculty" and name.lower().startswith("assistant professor"):
        return "Assistant Professor"  # "Gr. I" / "Gr. II" are not separate roles
    return name


MODULE_FLAGS = [f.name for f in GlobalsModuleaccess._meta.fields if f.get_internal_type() == "BooleanField"]


def _gives_access(name):
    """True if holding this designation opens at least one Fusion module.
    Every designation has a module-access row; most have every module off."""
    for flags in GlobalsModuleaccess.objects.filter(designation__iexact=name).values(*MODULE_FLAGS):
        if any(flags.values()):
            return True
    return False


def _staff_designation(plan, wanted):
    """The list designation for a staff member, unless it is an access role:
    the import never grants module access on its own."""
    if _gives_access(wanted):
        plan.notes.append(f"list designation {wanted} gives module access in Fusion; not assigned "
                          "(assign it in Manage Role Access if right)")
        return None
    return wanted


def _split_name(name):
    words = name.split()
    return (" ".join(words[:-1]), words[-1]) if len(words) > 1 else (name.strip(), "")


# -- matching -------------------------------------------------------------------
def _find(row):
    """(user, how) for the row, or (None, "") — or raises ValueError if ambiguous."""
    pf = row["pf_no"].strip()
    email = row["email"].strip().lower()
    if pf:
        extra = GlobalsExtrainfo.objects.filter(pf_no=pf).select_related("user").first()
        if extra:
            return extra.user, "PF No."
    if email:
        users = list(AuthUser.objects.filter(email__iexact=email)[:2])
        if len(users) > 1:
            raise ValueError(f"{email} is used by more than one account")
        if users:
            return users[0], "email"
        if email.endswith(INSTITUTE_DOMAIN):
            user = AuthUser.objects.filter(username__iexact=email.split("@")[0]).first()
            if user:
                return user, "username"
    wanted = _norm_name(row["name"])
    if wanted:
        candidates = [
            u for u in AuthUser.objects.filter(globalsextrainfo__user_type__in=KINDS)
            if _norm_name(f"{u.first_name} {u.last_name}") == wanted
        ]
        if len(candidates) > 1:
            raise ValueError(f"{len(candidates)} employees are named {row['name'].strip()}")
        if candidates:
            return candidates[0], "name"
    return None, ""


# -- planning (reads only) ---------------------------------------------------------
def plan_row(row, today, accept_name_matches=False):
    kind = (row.get("kind") or "").strip().lower()
    row = {**row, "pf_no": (row.get("pf_no") or "").strip()}
    plan = Plan(row=row, kind=kind, status=(row.get("status") or "").strip().upper())
    if kind not in KINDS:
        plan.problem = f"unknown kind {kind!r}"
        return plan
    if plan.status and plan.status not in faculty_status.LABELS:
        plan.problem = f"unknown status {row['status']!r} (use a code such as IN_SERVICE)"
        return plan
    if len(row["pf_no"]) > 20:
        plan.problem = "PF No. is longer than 20 characters"
        return plan
    try:
        plan.user, plan.match_by = _find(row)
    except ValueError as exc:
        plan.problem = str(exc)
        return plan
    if plan.match_by == "name" and not accept_name_matches:
        plan.problem = (f"matched by name only to {plan.user.username}: check it is the same person, "
                        "then rerun with --accept-name-matches")
        return plan
    if plan.user is None:
        _plan_create(plan, today)
    else:
        _plan_update(plan, today)
    return plan


def _plan_create(plan, today):
    row = plan.row
    email = row["email"].strip().lower()
    if not email.endswith(INSTITUTE_DOMAIN):
        plan.problem = (f"not in Fusion and the list has a personal email ({email or 'none'}); "
                        "needs an email decision")
        return
    username = email.split("@")[0]
    if len(username) > MAX_USERNAME:
        plan.problem = f"username {username} is longer than {MAX_USERNAME} characters"
        return
    title = TITLES.get(row["title"].strip().lower(), "")
    sex = row["gender"].strip().upper()[:1] or TITLE_SEX.get(title, "")
    if sex not in ("M", "F", "O"):
        plan.problem = "not in Fusion and gender is not known (no gender, title not Mr./Mrs./Ms.)"
        return
    if plan.kind == "faculty" and not _department(row["department"]):
        plan.problem = f"department {row['department']!r} is not in Fusion"
        return
    if not row["designation"].strip():
        plan.problem = "no designation"
        return
    if row["pf_no"].strip() and GlobalsExtrainfo.objects.filter(pf_no=row["pf_no"].strip()).exists():
        plan.problem = f"PF {row['pf_no']} is already used"
        return
    plan.create = True
    if plan.kind == "staff":
        plan.designation = ("", _staff_designation(plan, _designation_name(row, plan.kind)))
    else:
        plan.designation = ("", _designation_name(row, plan.kind))
    plan.status_change = ("", plan.status) if plan.status else None


def _plan_update(plan, today):
    row, user = plan.row, plan.user
    extra = GlobalsExtrainfo.objects.filter(user_id=user.id).select_related("department").first()
    if extra is None:
        plan.problem = f"{user.username} has no Fusion profile"
        return
    if extra.user_type not in KINDS:
        plan.problem = f"{user.username} is a {extra.user_type} in Fusion"
        return
    if extra.user_type != plan.kind:
        plan.problem = f"{user.username} is {extra.user_type} in Fusion but {plan.kind} in the list"
        return
    if plan.match_by == "name":
        plan.notes.append("matched by name only: check this is the same person")
    if not PROFILE[plan.kind].objects.filter(id=extra).exists():
        plan.add_profile = True

    # Profile fields.
    pf = row["pf_no"].strip()
    if pf and extra.pf_no != pf:
        holder = GlobalsExtrainfo.objects.filter(pf_no=pf).exclude(pk=extra.pk).first()
        if holder:
            plan.notes.append(f"PF {pf} is already {holder.id}'s; not set")
        else:
            plan.extra_updates["pf_no"] = (extra.pf_no, pf)
    title = TITLES.get(row["title"].strip().lower())
    flips = {TITLE_SEX.get(title), TITLE_SEX.get(extra.title)} == {"M", "F"}
    if title and extra.title != title and flips:
        plan.notes.append(f"title {title} in the list does not match {extra.title} in Fusion; not changed")
    elif title and extra.title != title:
        plan.extra_updates["title"] = (extra.title, title)
    sex = row["gender"].strip().upper()[:1]
    if sex in ("M", "F", "O") and extra.sex != sex:
        plan.extra_updates["sex"] = (extra.sex, sex)
    phone = _phone(row["phone"])
    if phone and extra.phone_no != phone:
        plan.extra_updates["phone_no"] = (extra.phone_no, phone)
    if row["phone"].strip() and not phone:
        plan.notes.append(f"phone {row['phone']!r} is not a 10-digit number; not set")
    if plan.kind == "faculty" and row["department"].strip():
        department = _department(row["department"])
        if department is None:
            plan.notes.append(f"department {row['department']!r} is not in Fusion; not changed")
        elif extra.department_id != department.id:
            old = extra.department.name if extra.department else ""
            plan.extra_updates["department"] = (old, department.name)

    # Account fields: never the name, never a personal email over an institute one.
    listed = f"{user.first_name} {user.last_name}".strip()
    if _norm_name(listed) != _norm_name(row["name"]):
        plan.notes.append(f'name in Fusion is "{listed}", list has "{row["name"].strip()}" (not changed)')
    email = row["email"].strip().lower()
    current = (user.email or "").strip().lower()
    if email and email != current:
        taken = AuthUser.objects.filter(email__iexact=email).exclude(pk=user.pk).exists()
        if current.endswith(INSTITUTE_DOMAIN):
            plan.notes.append(f"list has {email}; Fusion keeps {current}")
        elif taken:
            plan.notes.append(f"list has {email}, already used by another account; not set")
        elif email.endswith(INSTITUTE_DOMAIN) or not current:
            plan.user_updates["email"] = (current, email)

    # Designation.
    wanted = _designation_name(row, plan.kind)
    held = list(GlobalsHoldsdesignation.objects.filter(user_id=user.id)
                .values_list("designation__name", flat=True))
    if plan.kind == "faculty":
        basics = [name for name in held if name in FACULTY_BASICS]
        if wanted not in FACULTY_BASICS:
            plan.notes.append(f"{wanted} is not a faculty designation (Professor, Associate or Assistant "
                              "Professor); not changed")
        elif len(basics) > 1:
            plan.notes.append(f"holds {', '.join(basics)}; designation not changed")
        elif wanted not in basics:
            plan.designation = (basics[0] if basics else "", wanted)
    elif wanted not in held and _staff_designation(plan, wanted):
        held_basic = [d.name for d in GlobalsDesignation.objects.filter(
            designees__user_id=user.id, basic=True)]
        target = GlobalsDesignation.objects.filter(name__iexact=wanted).first()
        if target and target.basic and held_basic:
            plan.notes.append(f"list designation {wanted} is basic and {user.username} already holds the "
                              f"basic designation {held_basic[0]}; not changed")
        else:
            plan.designation = ("", wanted)

    # Status.
    changes = list(FacultyStatusChange.objects.filter(username=user.username))
    now = faculty_status.status_fields(user, extra, changes, today)["status"]
    if plan.status and plan.status != now:
        plan.status_change = (now, plan.status)


# -- applying ---------------------------------------------------------------------
def _designation(name, kind):
    found = GlobalsDesignation.objects.filter(name__iexact=name).first()
    if found:
        return found
    # A new office designation: never "basic" (a person holds one basic role).
    return GlobalsDesignation.objects.create(name=name, full_name=name, type="administrative",
                                             basic=False, category=kind)


def _apply_one(plan, operator, today):
    row = plan.row
    with transaction.atomic(using="system_db"), acting_as(operator, using=router.db_for_write(AuthUser)):
        if plan.create:
            email = row["email"].strip().lower()
            first, last = _split_name(row["name"].strip())
            user = AuthUser.objects.create(
                username=email.split("@")[0], password=make_password(None), first_name=first,
                last_name=last, email=email, is_staff=plan.kind == "staff", is_superuser=False,
                is_active=True, date_joined=timezone.now())
            title = TITLES.get(row["title"].strip().lower(), "")
            sex = row["gender"].strip().upper()[:1] or TITLE_SEX.get(title, "")
            extra = GlobalsExtrainfo.objects.create(
                id=user.username, user=user, title=title or ("Mr." if sex == "M" else "Ms."),
                sex=sex,
                date_of_birth=datetime.date(1970, 1, 1), user_status="PRESENT", address="NA",
                phone_no=_phone(row["phone"]) or 9999999999, user_type=plan.kind, about_me="NA",
                department=_department(row["department"]) if plan.kind == "faculty" else None,
                pf_no=row["pf_no"].strip() or None, date_modified=timezone.now())
            PROFILE[plan.kind].objects.create(id=extra)
            if plan.designation[1]:
                GlobalsHoldsdesignation.objects.create(
                    user=user, working=user, designation=_designation(plan.designation[1], plan.kind))
            plan.user = user
        else:
            user = plan.user
            extra = GlobalsExtrainfo.objects.get(user_id=user.id)
            if plan.extra_updates:
                values = {name: new for name, (_old, new) in plan.extra_updates.items()
                          if name != "department"}
                if "department" in plan.extra_updates:  # reported by name, stored by id
                    values["department"] = _department(row["department"])
                GlobalsExtrainfo.objects.filter(pk=extra.pk).update(**values,
                                                                    date_modified=timezone.now())
            if plan.user_updates:
                AuthUser.objects.filter(pk=user.pk).update(
                    **{name: new for name, (_old, new) in plan.user_updates.items()})
            if plan.add_profile:
                PROFILE[plan.kind].objects.create(id=extra)
            if plan.designation:
                old, new = plan.designation
                target = _designation(new, plan.kind)
                if old:
                    # Remove, then add: the ERP allows one basic designation per
                    # person and its trigger also checks updates in place.
                    GlobalsHoldsdesignation.objects.filter(user_id=user.id, designation__name=old).delete()
                GlobalsHoldsdesignation.objects.create(user=user, working=user, designation=target)
        if plan.status_change:
            faculty_status.set_status(user.username, plan.status_change[1], "", today.isoformat(),
                                      note_for(today), operator, today, kind=plan.kind)


# -- report -----------------------------------------------------------------------
def _show(value):
    return "—" if value in (None, "") else str(value)


def _describe(plan):
    if plan.problem:
        return [f"SKIP    {plan.label}: {plan.problem}"]
    status = plan.status_change
    status_text = ""
    if status:
        login = "login kept" if status[1] in faculty_status.KEEPS_LOGIN else "login cut"
        old = faculty_status.LABELS.get(status[0], status[0] or "none")
        status_text = f"status {old} -> {faculty_status.LABELS.get(status[1], status[1])} ({login})"
    if plan.create:
        row = plan.row
        lines = [f"CREATE  {plan.label} as {row['email'].strip().lower().split('@')[0]} ({plan.kind}"
                 f"{', ' + row['department'] if row['department'] else ''}, {plan.designation[1] or 'no designation'})",
                 f"        {status_text or 'no status in the list'}; no email sent, "
                 "set a password with Reset Password"]
        return lines + [f"        note: {text}" for text in plan.notes]
    changes = [f"{name}: {_show(old)} -> {_show(new)}"
               for name, (old, new) in {**plan.extra_updates, **plan.user_updates}.items()]
    if plan.designation:
        changes.append(f"designation: {_show(plan.designation[0])} -> {plan.designation[1]}")
    if plan.add_profile:
        changes.append(f"add missing {plan.kind} profile row")
    if status_text:
        changes.append(status_text)
    head = "UPDATE " if changes else "SAME   "
    lines = [f"{head} {plan.label} = {plan.user.username} [matched by {plan.match_by}]"]
    lines += [f"        {text}" for text in changes]
    lines += [f"        note: {text}" for text in plan.notes]
    return lines


def run(rows, apply=False, operator="import_employees", today=None, accept_name_matches=False):
    """Plan every row, report, and with ``apply`` write each plan."""
    today = today or faculty_status.today_ist()
    plans = [plan_row(row, today, accept_name_matches) for row in rows]
    seen = set()
    for plan in plans:
        if plan.problem:
            continue
        who = plan.user.pk if plan.user else plan.row["email"].strip().lower()
        if who in seen:
            plan.problem = "same person as an earlier row; skipped"
        seen.add(who)
    failed = []
    if apply:
        for plan in plans:
            if plan.problem:
                continue
            try:
                _apply_one(plan, operator, today)
            except Exception as exc:  # one person's failure must not stop the rest
                failed.append(plan)
                plan.problem = f"FAILED, nothing written for this person: {exc}"
    lines = [] if apply else ["DRY RUN: nothing written. Run again with --apply to write.", ""]
    for plan in plans:
        lines += _describe(plan)
    count = {
        "create": sum(p.create and not p.problem for p in plans),
        "update": sum(bool(not p.create and not p.problem and (p.extra_updates or p.user_updates
                      or p.designation or p.status_change or p.add_profile)) for p in plans),
        "skip": sum(bool(p.problem) for p in plans),
    }
    count["same"] = len(plans) - count["create"] - count["update"] - count["skip"]
    lines += ["", f"{len(plans)} rows: {count['create']} to create, {count['update']} to update, "
                  f"{count['same']} unchanged, {count['skip']} skipped" + (f", {len(failed)} failed" if failed else "")]
    return {"plans": plans, "report": "\n".join(lines), "count": count, "failed": failed}
