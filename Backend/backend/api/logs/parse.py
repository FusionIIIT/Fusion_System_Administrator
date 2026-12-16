"""Turn raw journal entries and nginx lines into LogEvent / RequestLog rows.

Pure functions: no database, no systemd, so they test on any machine.
"""
import datetime
import hashlib
import json
import re

from .masking import is_probe, mask_text, mask_url, path_pattern

# systemd's catalogue ids for unit lifecycle messages.
MSG_STARTED = "39f53479d3a045ac8e11786248231fbf"
MSG_STOPPING = "de5b426a63be47a7b6ac3eaac82e2f6f"
MSG_STOPPED = "9d1aaa27d60140bd96365438aad20286"
MSG_FAILED = "be02cf6855d2428ba40df7e9d022f03d"
_LIFECYCLE = {MSG_STARTED: "info", MSG_STOPPING: "warning", MSG_STOPPED: "warning", MSG_FAILED: "error"}

# A restart of one of these is a deploy marker on the activity chart.
DEPLOY_UNITS = {"fusion-client-backend.service", "fusion-sysadmin.service"}

# Info lines worth keeping: console logins feed Admin activity and Security.
# INFO lines kept: console logins (Admin activity) and the User activity lines.
KEEP_INFO_LOGGERS = {"backend.auth", "applications.globals.auth", "applications.audit", "api.audit"}
ACTION_KINDS = {"login", "login_failed", "logout", "write"}

PLAIN_LOGGER = "stderr"
_LEVELS = {"debug", "info", "warning", "error", "critical"}
_GUNICORN_LEVEL = re.compile(r"\[(CRITICAL|ERROR|WARNING)\]")
_FRAME = re.compile(r'^\s*File "([^"]+)", line \d+, in (.+)$')
_LIBRARY_PATH = ("site-packages", "dist-packages", "/lib/python", "<frozen")
_APP_ROOTS = ("FusionIIIT/", "Backend/backend/")


def _text(value):
    if isinstance(value, list):  # journald sends non-UTF-8 messages as a byte array
        try:
            return bytes(v & 0xFF for v in value).decode("utf-8", errors="replace")
        except Exception:
            return ""
    return "" if value is None else str(value)


def _cursor_key(cursor):
    return cursor if len(cursor) <= 255 else hashlib.sha1(cursor.encode()).hexdigest()


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _priority_level(priority):
    p = _as_int(priority)
    if p is None:
        return "info"
    return "error" if p <= 3 else "warning" if p == 4 else "info"


def _empty_row(**values):
    row = {"logger": "", "message": "", "method": "", "path": "", "path_pattern": "", "status": None,
           "user": "", "ip": "", "request_id": "", "exc_type": "", "traceback": "", "kind": "log"}
    row.update(values)
    return row


def parse_journal_entry(entry, unit_apps):
    """One ``journalctl -o json`` object -> a LogEvent-shaped dict, or None when not stored."""
    cursor = entry.get("__CURSOR")
    if not cursor:
        return None
    unit = entry.get("_SYSTEMD_UNIT") or ""
    if unit not in unit_apps and entry.get("UNIT") in unit_apps:
        unit = entry["UNIT"]  # systemd's own message about one of our units
    app = unit_apps.get(unit)
    if not app:
        return None
    micros = _as_int(entry.get("__REALTIME_TIMESTAMP"))
    if micros is None:
        return None
    ts = datetime.datetime.fromtimestamp(micros / 1e6, tz=datetime.timezone.utc)
    base = {"ts": ts, "app": app, "unit": unit, "source_cursor": _cursor_key(cursor)}
    if "MESSAGE" in entry and entry["MESSAGE"] is None:
        # journalctl prints null for a field it will not show in full; keep a trace of it.
        return _empty_row(**base, level="warning", logger=PLAIN_LOGGER, message="message too large to read")
    message = _text(entry.get("MESSAGE"))

    lifecycle = _LIFECYCLE.get(entry.get("MESSAGE_ID", ""))
    if lifecycle and entry.get("UNIT") == unit:
        kind = "deploy" if entry["MESSAGE_ID"] == MSG_STARTED and unit in DEPLOY_UNITS else "service"
        return _empty_row(**base, level=lifecycle, kind=kind, logger="systemd", message=mask_text(message))

    stripped = message.strip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if isinstance(data, dict) and "level" in data and "message" in data:
            return _from_json(data, base)
        if data is None and stripped.startswith('{"ts"'):
            # An app line cut short (journald line limit): keep it, it was ours.
            level = "error" if re.search(r'"level":\s*"(error|critical)"', stripped) else "warning"
            return _empty_row(**base, level=level, logger=PLAIN_LOGGER, message=mask_text(stripped))

    marker = _GUNICORN_LEVEL.search(message)
    if marker:
        level = {"CRITICAL": "critical", "ERROR": "error", "WARNING": "warning"}[marker.group(1)]
        if level == "critical":
            level = "error"
    else:
        level = _priority_level(entry.get("PRIORITY"))
    if level in ("debug", "info"):
        return None
    return _empty_row(**base, level=level, logger=PLAIN_LOGGER, message=mask_text(message))


def _from_json(data, base):
    level = str(data.get("level", "")).lower()
    level = {"warn": "warning", "fatal": "critical"}.get(level, level)
    if level not in _LEVELS:
        level = "warning"
    logger = str(data.get("logger") or "")
    if level in ("debug", "info") and logger not in KEEP_INFO_LOGGERS:
        return None
    path = mask_url(str(data.get("path") or ""))
    return _empty_row(
        **base,
        level=level,
        logger=logger,
        message=mask_text(data.get("message")),
        method=str(data.get("method") or ""),
        path=path,
        path_pattern=path_pattern(path) if path else "",
        status=_as_int(data.get("status")),
        user=str(data.get("user") or data.get("username") or ""),
        ip=str(data.get("ip") or ""),
        request_id=str(data.get("request_id") or ""),
        exc_type=str(data.get("exc_type") or ""),
        traceback=mask_text(data.get("traceback")),
        # User activity (ingest routes rows with an action to UserAction).
        action=str(data.get("action") or "") if data.get("action") in ACTION_KINDS else "",
        role=str(data.get("role") or "")[:100],
        role_verified=data.get("role_verified") if isinstance(data.get("role_verified"), bool) else None,
    )


def _ms(value):
    first = str(value or "").split(",")[0].strip()
    try:
        return int(round(float(first) * 1000))
    except ValueError:
        return None


def _dash(value):
    value = "" if value is None else str(value)
    return "" if value == "-" else value


def parse_nginx_line(line):
    """One line of the fusion_json access log -> a RequestLog-shaped dict, or None."""
    try:
        data = json.loads(line)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    try:
        ts = datetime.datetime.fromisoformat(str(data.get("time", "")))
    except ValueError:
        return None
    if ts.tzinfo is None:
        return None
    uri = str(data.get("uri") or "")
    method = str(data.get("method") or "")
    path = mask_url(uri)
    return {
        "ts": ts.astimezone(datetime.timezone.utc),
        "app": "sysadmin" if uri.startswith("/sysadmin/") or uri == "/sysadmin" else "fusion",
        "method": method,
        "path": path,
        "path_pattern": path_pattern(path),
        "status": _as_int(data.get("status")),
        "bytes": _as_int(data.get("bytes")),
        "request_time_ms": _ms(data.get("request_time")),
        "upstream_time_ms": _ms(data.get("upstream_time")),
        "ip": _dash(data.get("remote_addr")),
        "forwarded_for": _dash(data.get("x_forwarded_for")),
        "user_agent": _dash(data.get("user_agent")),
        "referer": mask_url(_dash(data.get("referer"))),
        "request_id": _dash(data.get("request_id")),
        "probe": is_probe(method, uri),
        # $request_id is random per request, so the raw line is unique per request.
        "line_key": hashlib.sha1(line.encode("utf-8", "replace")).hexdigest(),
    }


def _app_relative(path):
    for root in _APP_ROOTS:
        if root in path:
            return path.rsplit(root, 1)[1]
    return path


def fingerprint(app, exc_type, traceback, logger, message):
    """-> (fingerprint, culprit, title). Same app + exception type + in-app frame = same issue."""
    frames = []
    for line in (traceback or "").splitlines():
        match = _FRAME.match(line)
        if match:
            frames.append((match.group(1), match.group(2).strip()))
    if frames:
        in_app = [f for f in frames if not any(lib in f[0] for lib in _LIBRARY_PATH)]
        path, func = (in_app or frames)[-1]
        culprit = f"{_app_relative(path)}:{func}"
        last = [ln.strip() for ln in traceback.splitlines() if ln.strip()]
        title = last[-1] if last else (exc_type or "")
        key = f"{app}|{exc_type}|{culprit}"
    else:
        culprit = logger or ""
        title = (message or "").strip().splitlines()[0] if (message or "").strip() else (exc_type or "")
        normal = re.sub(r"\d+", "#", message or "")[:200]
        key = f"{app}|{logger}|{normal}"
    return hashlib.sha1(key.encode("utf-8", "replace")).hexdigest(), culprit[:300], mask_text(title)[:200]
