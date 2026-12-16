"""Plain-language names for logged requests: "Examination · Upload grades · CS3011"."""
import re
from urllib.parse import parse_qsl, urlsplit

MODULES = {
    "examination": "Examination",
    "academic-procedures": "Academic procedures",
    "aims": "Academic information",
    "programme_curriculum": "Programme curriculum",
    "eis": "Faculty profile",
    "spacs": "Scholarships",
    "api": "Account",
    "": "Account",
}
SYSTEM_ADMIN = "System Admin"

# The most frequent writes, named by hand; others are derived from the URL.
ACTION_NAMES = {
    "upload_grades_prof": "Upload grades",
    "submitGradesProf": "Submit grades",
    "validate_dean_submit": "Dean validates grades",
    "submit_phd_milestone_grades": "Submit PhD milestone grades",
    "final_registration": "Final registration",
    "pre_registration": "Pre-registration",
    "login": "Log in",
    "logout": "Log out",
}
KIND_ACTIONS = {"login": "Log in", "login_failed": "Failed login", "logout": "Log out"}

_COURSE = re.compile(r"^[A-Z]{2,4}\d{3,4}[A-Z]?$", re.I)
_ROLL = re.compile(r"^\d{2}[A-Z]{3,4}\d{3}$", re.I)
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SKIP = {"api", "sysadmin"}


def _words(segment):
    words = [w for w in re.split(r"[_\-\s]+", _CAMEL.sub(" ", segment)) if w]
    text = " ".join(w.lower() for w in words)
    return text[:1].upper() + text[1:]


def _subject(values):
    for value in values:
        if _ROLL.match(value) or _COURSE.match(value):
            return value.upper()
    return ""


def module_of(path, app="fusion"):
    if app == "sysadmin":
        return SYSTEM_ADMIN
    first = (urlsplit(path or "").path.strip("/").split("/") or [""])[0]
    return MODULES.get(first, _words(first) if first else "Account")


def describe(method, path, app="fusion"):
    """{"module", "action", "subject"} for one request."""
    parts = urlsplit(path or "")
    segments = [s for s in parts.path.strip("/").split("/") if s]
    module = module_of(path, app)
    if app != "sysadmin" and segments and segments[0] in MODULES:
        segments = segments[1:]
    named = [s for s in segments if s not in _SKIP and not s.isdigit() and not _subject([s])]
    if app == "sysadmin":
        action = _words(" ".join(named))
    else:
        last = named[-1] if named else ""
        action = ACTION_NAMES.get(last) or (_words(last) if last else "")
    subject = _subject([v for _, v in parse_qsl(parts.query)] + segments)
    return {"module": module, "action": action, "subject": subject}
