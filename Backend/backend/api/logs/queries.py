"""Read side of the Logs page: filters, charts, summaries and the merged activity list."""
import csv
import datetime
import math

from django.conf import settings
from django.db import connections
from django.db.models import Aggregate, Count, FloatField, Max, Min, Q
from django.db.models.functions import TruncHour, TruncMinute
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ..models import (ArchiveLog, BackupRecord, CollectorState, FacultyStatusChange, HealthSnapshot,
                      LogEvent, LogIssue, RequestLog, RestoreRecord)
from ..models.faculty_status import STATUS_CHOICES
from ..services.role_history import DISPLAY_TZ, INITIAL_NOTE, source_label

DB = "system_db"
APPS = ("fusion", "sysadmin")
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
CSV_CAP = 50000
ERROR_LEVELS = ("error", "critical")
LOGIN_FAILED_MESSAGES = ("login failed", "console login failed")
IAM_NOT_FAILURES = ("success", "unlocked")
NO_TRACEBACK_NOTE = "No traceback recorded: this view handles its own errors without logging them."
SPARK_BUCKETS = 24
ACTIVITY_PER_SOURCE = 2000
TAIL_LIMIT = 200


class BadParams(ValueError):
    pass


# -- parameters ----------------------------------------------------------------
def _when(value, label):
    parsed = parse_datetime(value)
    if parsed is None:
        raise BadParams(f"{label} must be a date and time (ISO 8601).")
    if timezone.is_naive(parsed):
        parsed = parsed.replace(tzinfo=DISPLAY_TZ)  # the page works in IST
    return parsed


def _int(value, label, default):
    if value in (None, ""):
        return default
    try:
        return int(value)
    except ValueError:
        raise BadParams(f"{label} must be a number.")


def _values(raw):
    return [v.strip() for v in (raw or "").split(",") if v.strip()]


def any_of(field, values, lookup="exact"):
    """Q matching a row whose field equals any of the values."""
    q = Q()
    for value in values:
        q |= Q(**{f"{field}__{lookup}": value})
    return q


class Filters:
    """The query string every list shares (spec §5)."""

    def __init__(self, params):
        now = timezone.now()
        self.to = _when(params["to"], "To") if params.get("to") else now
        self.frm = (_when(params["from"], "From") if params.get("from")
                    else self.to - datetime.timedelta(hours=24))
        if self.frm >= self.to:
            raise BadParams("From must be before To.")
        apps = [a.strip() for a in (params.get("app") or "").split(",") if a.strip()]
        if any(a not in APPS for a in apps):
            raise BadParams("App must be fusion or sysadmin.")
        self.apps = apps or list(APPS)
        self.q = (params.get("q") or "").strip()
        # Click-to-filter fields take several values, comma-separated: any of them matches.
        self.level = _values(params.get("level"))
        self.status = _values(params.get("status"))
        self.ip = _values(params.get("ip"))
        self.user = _values(params.get("user"))
        self.path_pattern = _values(params.get("path_pattern"))
        self.method = [m.upper() for m in _values(params.get("method"))]
        self.probe = (params.get("probe") or "").strip().lower()
        self.page = max(1, _int(params.get("page"), "Page", 1))
        self.page_size = min(MAX_PAGE_SIZE, max(1, _int(params.get("page_size"), "Page size", DEFAULT_PAGE_SIZE)))
        # Not "format": DRF reserves that query parameter for its own renderers.
        self.csv = params.get("export") == "csv"
        if any(not (st.isdigit() or st in ("2xx", "3xx", "4xx", "5xx")) for st in self.status):
            raise BadParams("Status must be a code such as 404, or 2xx/3xx/4xx/5xx.")

    @property
    def span(self):
        return self.to - self.frm

    def previous(self):
        """The same filters over the equal period just before this one."""
        other = object.__new__(Filters)
        other.__dict__.update(self.__dict__)
        other.frm, other.to = self.frm - self.span, self.frm
        return other


def _status_q(statuses):
    q = Q()
    for status in statuses:
        if status.endswith("xx"):
            low = int(status[0]) * 100
            q |= Q(status__gte=low, status__lt=low + 100)
        else:
            q |= Q(status=int(status))
    return q


def events(f, apply_range=True):
    qs = LogEvent.objects.using(DB).filter(app__in=f.apps)
    if apply_range:
        qs = qs.filter(ts__gte=f.frm, ts__lte=f.to)
    if f.level:
        levels = set(f.level)
        if "error" in levels:
            levels |= set(ERROR_LEVELS)
        qs = qs.filter(level__in=levels)
    if f.status:
        qs = qs.filter(_status_q(f.status))
    for field in ("ip", "user", "path_pattern", "method"):
        if getattr(f, field):
            qs = qs.filter(**{f"{field}__in": getattr(f, field)})
    if f.q:
        qs = qs.filter(Q(message__icontains=f.q) | Q(path__icontains=f.q) | Q(user__icontains=f.q)
                       | Q(ip__icontains=f.q) | Q(exc_type__icontains=f.q))
    return qs


def requests(f, apply_range=True):
    qs = RequestLog.objects.using(DB).filter(app__in=f.apps)
    if apply_range:
        qs = qs.filter(ts__gte=f.frm, ts__lte=f.to)
    if f.status:
        qs = qs.filter(_status_q(f.status))
    for field in ("ip", "path_pattern", "method"):
        if getattr(f, field):
            qs = qs.filter(**{f"{field}__in": getattr(f, field)})
    if f.probe in ("1", "true", "yes"):
        qs = qs.filter(probe=True)
    elif f.probe in ("0", "false", "no"):
        qs = qs.filter(probe=False)
    if f.q:
        qs = qs.filter(Q(path__icontains=f.q) | Q(ip__icontains=f.q) | Q(user_agent__icontains=f.q))
    return qs


def error_events(f, apply_range=True):
    return events(f, apply_range).filter(kind="log", level__in=ERROR_LEVELS)


# -- time buckets --------------------------------------------------------------
IST_OFFSET = 19800  # buckets line up with IST clock times


def bucket_seconds(span):
    hours = span.total_seconds() / 3600
    return 60 if hours <= 1 else 900 if hours <= 24 else 7200 if hours <= 24 * 7 else 21600


def _bucket_start(dt, size):
    epoch = int(dt.timestamp())
    return (epoch + IST_OFFSET) // size * size - IST_OFFSET


def _counts(qs, size, field="ts", **extra):
    """{bucket epoch: {"n": count, extra...}} — grouped in the database by minute or hour."""
    trunc = TruncMinute if size < 3600 else TruncHour
    rows = (qs.annotate(_slot=trunc(field, tzinfo=datetime.timezone.utc)).values("_slot")
            .annotate(n=Count("id"), **extra).order_by())
    out = {}
    for row in rows:
        key = _bucket_start(row["_slot"], size)
        slot = out.setdefault(key, {})
        for name, value in row.items():
            if name != "_slot":
                slot[name] = slot.get(name, 0) + (value or 0)
    return out


def _iso(dt):
    return dt.isoformat() if dt else None


def series(f):
    size = bucket_seconds(f.span)
    reqs = _counts(requests(f), size, server_errors=Count("id", filter=Q(status__gte=500)))
    errs = _counts(error_events(f), size)
    out = []
    start, end = _bucket_start(f.frm, size), _bucket_start(f.to, size)
    for key in range(start, end + 1, size):
        out.append({
            "t": _iso(datetime.datetime.fromtimestamp(key, tz=datetime.timezone.utc)),
            "requests": reqs.get(key, {}).get("n", 0),
            "server_errors": reqs.get(key, {}).get("server_errors", 0),
            "errors": errs.get(key, {}).get("n", 0),
        })
    return size, out


# -- overview ------------------------------------------------------------------
def _failed_logins(f):
    from iam.models import LoginAttempt

    ours = events(f).filter(kind="log", message__in=LOGIN_FAILED_MESSAGES).count()
    iam = (LoginAttempt.objects.filter(at__gte=f.frm, at__lte=f.to)
           .exclude(outcome__in=IAM_NOT_FAILURES).count())
    return ours + iam


def _kpis(f):
    reqs = requests(f).aggregate(n=Count("id"), bad=Count("id", filter=Q(status__gte=500)))
    return {
        "errors": error_events(f).count(),
        "requests": reqs["n"],
        "server_error_rate": (reqs["bad"] / reqs["n"]) if reqs["n"] else 0.0,
        "failed_logins": _failed_logins(f),
    }


def overview(f):
    now, before = _kpis(f), _kpis(f.previous())
    size, buckets = series(f)
    deploys = events(f).filter(kind="deploy").order_by("ts").values("ts", "unit", "app")
    return {
        "from": _iso(f.frm), "to": _iso(f.to),
        "kpis": {k: {"value": now[k], "previous": before[k]} for k in now},
        "bucket_seconds": size,
        "series": buckets,
        "deploys": [{"ts": _iso(d["ts"]), "unit": d["unit"], "app": d["app"]} for d in deploys],
        "fusion_logging_seen": LogEvent.objects.using(DB).filter(app="fusion", kind="log")
                                       .exclude(logger="stderr").exists(),
    }


# -- issues --------------------------------------------------------------------
def _issue_dict(issue):
    return {
        "id": issue.pk, "app": issue.app, "exc_type": issue.exc_type, "title": issue.title,
        "culprit": issue.culprit, "first_seen": _iso(issue.first_seen), "last_seen": _iso(issue.last_seen),
        "count": issue.count, "status": issue.status, "resolved_at": _iso(issue.resolved_at),
        "resolved_by": issue.resolved_by, "status_changed_by": issue.status_changed_by,
    }


def issues(f, status="open", sort="last_seen"):
    in_range = Q(events__ts__gte=f.frm, events__ts__lte=f.to)
    qs = (LogIssue.objects.using(DB).filter(app__in=f.apps, last_seen__gte=f.frm, first_seen__lte=f.to)
          .annotate(count_in_range=Count("events", filter=in_range),
                    users_hit=Count("events__user", filter=in_range & ~Q(events__user=""), distinct=True)))
    if status != "all":
        qs = qs.filter(status=status)
    if f.q:
        qs = qs.filter(Q(title__icontains=f.q) | Q(culprit__icontains=f.q) | Q(exc_type__icontains=f.q))
    order = {"frequent": ["-count_in_range", "-last_seen"], "newest": ["-first_seen"],
             "last_seen": ["-last_seen"]}[sort]
    qs = qs.order_by(*order, "-id")
    total = qs.count()
    page = list(qs[(f.page - 1) * f.page_size: f.page * f.page_size])
    sparks = _sparklines(f, [i.pk for i in page])
    results = []
    for issue in page:
        item = _issue_dict(issue)
        item.update(count_in_range=issue.count_in_range, users_hit=issue.users_hit,
                    sparkline=sparks.get(issue.pk, [0] * SPARK_BUCKETS))
        results.append(item)
    return {"count": total, "page": f.page, "page_size": f.page_size, "results": results}


def _sparklines(f, ids):
    if not ids:
        return {}
    width = f.span.total_seconds() / SPARK_BUCKETS
    trunc = TruncMinute if f.span <= datetime.timedelta(days=2) else TruncHour
    rows = (LogEvent.objects.using(DB).filter(issue_id__in=ids, ts__gte=f.frm, ts__lte=f.to)
            .annotate(_slot=trunc("ts", tzinfo=datetime.timezone.utc)).values("issue_id", "_slot")
            .annotate(n=Count("id")).order_by())
    out = {}
    for row in rows:
        index = min(SPARK_BUCKETS - 1, max(0, int((row["_slot"] - f.frm).total_seconds() // width)))
        out.setdefault(row["issue_id"], [0] * SPARK_BUCKETS)[index] += row["n"]
    return out


def event_dict(event):
    return {
        "id": event.pk, "ts": _iso(event.ts), "app": event.app, "unit": event.unit, "level": event.level,
        "kind": event.kind, "logger": event.logger, "message": event.message, "method": event.method,
        "path": event.path, "path_pattern": event.path_pattern, "status": event.status, "user": event.user,
        "ip": event.ip, "request_id": event.request_id, "exc_type": event.exc_type,
        "traceback": event.traceback, "issue_id": event.issue_id,
    }


def request_dict(row):
    return {
        "id": row.pk, "ts": _iso(row.ts), "app": row.app, "method": row.method, "path": row.path,
        "path_pattern": row.path_pattern, "status": row.status, "bytes": row.bytes,
        "request_time_ms": row.request_time_ms, "upstream_time_ms": row.upstream_time_ms, "ip": row.ip,
        "forwarded_for": row.forwarded_for, "user_agent": row.user_agent, "referer": row.referer,
        "request_id": row.request_id, "probe": row.probe,
    }


def issue_detail(issue):
    occurrences = list(issue.events.using(DB).order_by("-ts", "-id")[:50])
    ids = {e.request_id for e in occurrences if e.request_id}
    linked = {r.request_id: r for r in RequestLog.objects.using(DB).filter(request_id__in=ids)} if ids else {}
    out = []
    for event in occurrences:
        item = event_dict(event)
        row = linked.get(event.request_id) if event.request_id else None
        item["request"] = request_dict(row) if row else None
        missing = (event.app == "fusion" and not event.traceback
                   and (event.status == 500 or event.message.startswith("Internal Server Error")))
        item["no_traceback_note"] = NO_TRACEBACK_NOTE if missing else ""
        out.append(item)
    return {"issue": _issue_dict(issue), "occurrences": out}


def set_issue_status(issue, status, username):
    issue.status = status
    issue.status_changed_by = username
    if status == "resolved":
        issue.resolved_at, issue.resolved_by = timezone.now(), username
    elif status == "open":
        issue.resolved_at = None
    issue.save(using=DB)
    return _issue_dict(issue)


# -- requests ------------------------------------------------------------------
class Percentile95(Aggregate):
    function = "percentile_cont"
    template = "%(function)s(0.95) WITHIN GROUP (ORDER BY %(expressions)s)"
    output_field = FloatField()


def _slowest(qs, limit=10):
    timed = qs.exclude(request_time_ms__isnull=True)
    if connections[DB].vendor == "postgresql":
        rows = (timed.values("path_pattern").annotate(p95=Percentile95("request_time_ms"), n=Count("id"))
                .order_by("-p95")[:limit])
        return [{"path_pattern": r["path_pattern"], "p95_ms": int(round(r["p95"] or 0)), "count": r["n"]}
                for r in rows]
    groups = {}
    for pattern, ms in timed.values_list("path_pattern", "request_time_ms").iterator():
        groups.setdefault(pattern, []).append(ms)
    out = []
    for pattern, values in groups.items():
        values.sort()
        rank = 0.95 * (len(values) - 1)
        low, high = values[math.floor(rank)], values[math.ceil(rank)]
        out.append({"path_pattern": pattern, "p95_ms": int(round(low + (high - low) * (rank - math.floor(rank)))),
                    "count": len(values)})
    return sorted(out, key=lambda r: -r["p95_ms"])[:limit]


def _top(qs, status_q, limit=10):
    rows = qs.filter(status_q).values("path_pattern").annotate(count=Count("id")).order_by("-count", "path_pattern")
    return [{"path_pattern": r["path_pattern"], "count": r["count"]} for r in rows[:limit]]


def request_summary(f):
    qs = requests(f)
    statuses = qs.values("status").annotate(count=Count("id")).order_by("status")
    return {
        "slowest": _slowest(qs),
        "most_4xx": _top(qs, Q(status__gte=400, status__lt=500)),
        "most_5xx": _top(qs, Q(status__gte=500)),
        "statuses": [{"status": s["status"], "count": s["count"]} for s in statuses],
    }


# -- security ------------------------------------------------------------------
def security(f):
    from iam.models import LoginAttempt

    server_ips = set(settings.LOGS_SERVER_IPS)
    attempts = []
    for row in events(f).filter(kind="log", message__in=LOGIN_FAILED_MESSAGES).values("user", "ip", "ts", "app"):
        attempts.append((row["user"], row["ip"], row["ts"], row["app"]))
    for row in (LoginAttempt.objects.filter(at__gte=f.frm, at__lte=f.to).exclude(outcome__in=IAM_NOT_FAILURES)
                .values("username", "ip", "at")[:20000]):
        attempts.append((row["username"], row["ip"] or "", row["at"], "iam"))
    by_user, by_ip = {}, {}
    for user, ip, ts, source in attempts:
        entry = by_user.setdefault(user, {"username": user, "count": 0, "last_seen": ts, "sources": set()})
        entry["count"] += 1
        entry["last_seen"] = max(entry["last_seen"], ts)
        entry["sources"].add(source)
        if ip and ip not in server_ips:
            ip_entry = by_ip.setdefault(ip, {"ip": ip, "count": 0, "last_seen": ts, "users": set()})
            ip_entry["count"] += 1
            ip_entry["last_seen"] = max(ip_entry["last_seen"], ts)
            ip_entry["users"].add(user)

    def finish(rows, set_key):
        rows = sorted(rows, key=lambda r: (-r["count"], r.get("username") or r.get("ip")))[:50]
        for row in rows:
            row["last_seen"] = _iso(row["last_seen"])
            row[set_key] = sorted(row[set_key])
        return rows

    probe_qs = requests(f).filter(probe=True)
    probes = (probe_qs.values("ip").annotate(count=Count("id"), last_seen=Max("ts"), first_seen=Min("ts"))
              .order_by("-count")[:50])
    top = (requests(f).exclude(ip="").values("ip")
           .annotate(count=Count("id"), errors=Count("id", filter=Q(status__gte=400)),
                     probes=Count("id", filter=Q(probe=True)))
           .order_by("-count")[:20])
    return {
        "failed_by_user": finish(list(by_user.values()), "sources"),
        "failed_by_ip": finish(list(by_ip.values()), "users"),
        "probes": [dict(r, last_seen=_iso(r["last_seen"]), first_seen=_iso(r["first_seen"])) for r in probes],
        "recent_probes": [request_dict(r) for r in probe_qs.order_by("-ts")[:50]],
        "top_ips": list(top),
    }


# -- admin activity ------------------------------------------------------------
STATUS_LABELS = dict(STATUS_CHOICES)
ACTIVITY_KINDS = ("backup", "restore", "archive", "faculty_status", "role", "console_login", "iam_login")


def _item(ts, kind, actor, action, target, detail, link):
    return {"ts": ts, "kind": kind, "actor": actor or "", "action": action, "target": target or "",
            "detail": detail or "", "link": link}


def activity(f, kind="", actor=""):
    lo, hi, cap = f.frm, f.to, ACTIVITY_PER_SOURCE
    items = []
    wanted = set(kind.split(",")) if kind else set(ACTIVITY_KINDS)
    if "backup" in wanted:
        for b in BackupRecord.objects.filter(created_at__gte=lo, created_at__lte=hi).order_by("-created_at")[:cap]:
            detail = b.error_message[:200] if b.status == "failed" else f"{b.size_bytes} bytes"
            items.append(_item(b.created_at, "backup", "", f"Backup {b.status}", b.db_name, detail, "/backups"))
    if "restore" in wanted:
        for r in RestoreRecord.objects.filter(started_at__gte=lo, started_at__lte=hi).order_by("-started_at")[:cap]:
            items.append(_item(r.started_at, "restore", "", f"Restore {r.status}", r.db_name,
                               r.error_message[:200], "/backups"))
    if "archive" in wanted:
        for a in ArchiveLog.objects.filter(created_at__gte=lo, created_at__lte=hi).order_by("-created_at")[:cap]:
            items.append(_item(a.created_at, "archive", a.performed_by, a.get_action_display(), a.username,
                               f"{a.previous_status} → {a.new_status}",
                               "/archive/faculty" if a.user_type == "faculty" else "/archive/students"))
    if "faculty_status" in wanted:
        for c in (FacultyStatusChange.objects.filter(created_at__gte=lo, created_at__lte=hi)
                  .order_by("-created_at")[:cap]):
            label = c.other_text if c.status == "OTHER" and c.other_text else STATUS_LABELS.get(c.status, c.status)
            items.append(_item(c.created_at, "faculty_status", c.changed_by, f"Status: {label}", c.username,
                               c.remarks, "/UserManagement/FacultyStatus"))
    if "role" in wanted:
        items += _role_items(lo, hi, cap)
    if "console_login" in wanted:
        for e in (LogEvent.objects.using(DB).filter(logger="backend.auth", ts__gte=lo, ts__lte=hi)
                  .order_by("-ts")[:cap]):
            failed = e.level != "info"
            items.append(_item(e.ts, "console_login", e.user,
                               "Console login failed" if failed else "Console login", "System Admin", e.ip, None))
    if "iam_login" in wanted:
        from iam.models import LoginAttempt
        for a in (LoginAttempt.objects.filter(at__gte=lo, at__lte=hi).exclude(outcome="success")
                  .order_by("-at")[:cap]):
            items.append(_item(a.at, "iam_login", a.username, f"IAM login: {a.outcome.replace('_', ' ')}",
                               "IAM", a.ip or "", None))
    if actor:
        needle = actor.lower()
        items = [i for i in items if needle in i["actor"].lower()]
    if f.q:
        needle = f.q.lower()
        items = [i for i in items if any(needle in str(i[k]).lower() for k in ("actor", "action", "target", "detail"))]
    items.sort(key=lambda i: i["ts"], reverse=True)
    for item in items:
        item["ts"] = _iso(item["ts"])
    return items


def _role_items(lo, hi, cap):
    from ..models.erp import RoleHistory

    try:
        rows = list(RoleHistory.objects.filter(changed_at__gte=lo, changed_at__lte=hi)
                    .exclude(note=INITIAL_NOTE).exclude(designation="student").order_by("-changed_at")[:cap])
    except Exception:  # role history not installed on this database yet
        return []
    return [_item(r.changed_at, "role", source_label(r),
                  "Role given" if r.action == "assigned" else "Role removed", r.username, r.designation,
                  "/RoleManagement/RoleHistory") for r in rows]


# -- live tail -----------------------------------------------------------------
def parse_cursor(value):
    if not value:
        return None
    try:
        event_id, request_id = (int(part) for part in value.split(":"))
    except ValueError:
        raise BadParams("Cursor must look like 12:34.")
    return event_id, request_id


def tail(f, after):
    ev = events(f, apply_range=False)
    rq = requests(f, apply_range=False)
    if after is None:
        ev_rows = list(ev.order_by("-id")[:100])
        rq_rows = list(rq.order_by("-id")[:100])
        last_e = LogEvent.objects.using(DB).aggregate(m=Max("id"))["m"] or 0
        last_r = RequestLog.objects.using(DB).aggregate(m=Max("id"))["m"] or 0
    else:
        ev_rows = list(ev.filter(id__gt=after[0]).order_by("id")[:TAIL_LIMIT])
        rq_rows = list(rq.filter(id__gt=after[1]).order_by("id")[:TAIL_LIMIT])
        last_e = max([after[0]] + [e.pk for e in ev_rows])
        last_r = max([after[1]] + [r.pk for r in rq_rows])
    items = [{"type": "event", "id": e.pk, "ts": e.ts, "app": e.app, "level": e.level, "status": e.status,
              "text": e.message, "path": e.path, "ip": e.ip, "issue_id": e.issue_id} for e in ev_rows]
    items += [{"type": "request", "id": r.pk, "ts": r.ts, "app": r.app,
               "level": "error" if (r.status or 0) >= 500 else "warning" if (r.status or 0) >= 400 else "info",
               "status": r.status, "text": f"{r.method} {r.path} {r.status} {r.request_time_ms or 0}ms",
               "path": r.path, "ip": r.ip, "issue_id": None} for r in rq_rows]
    items.sort(key=lambda i: (i["ts"], i["type"], i["id"]))
    items = items[-TAIL_LIMIT:]
    for item in items:
        item["ts"] = _iso(item["ts"])
    return {"items": items, "cursor": f"{last_e}:{last_r}"}


# -- health --------------------------------------------------------------------
def _snapshot_dict(s):
    return {
        "ts": _iso(s.ts), "units": s.units, "disk_free_bytes": s.disk_free_bytes,
        "disk_total_bytes": s.disk_total_bytes, "erp_db_bytes": s.erp_db_bytes,
        "system_db_bytes": s.system_db_bytes, "sysadmin_backup_at": _iso(s.sysadmin_backup_at),
        "sysadmin_backup_ok": s.sysadmin_backup_ok, "nightly_backup_at": _iso(s.nightly_backup_at),
        "nightly_backup_state": s.nightly_backup_state, "audit": s.audit or {},
    }


def health():
    now = timezone.now()
    latest = HealthSnapshot.objects.using(DB).order_by("-ts").first()
    beat = CollectorState.objects.using(DB).filter(name="heartbeat").values_list("heartbeat_at", flat=True).first()
    timeline = {}
    rows = (HealthSnapshot.objects.using(DB).filter(ts__gte=now - datetime.timedelta(hours=24))
            .order_by("ts").values_list("ts", "units"))
    for ts, units in rows:
        for unit, state in (units or {}).items():
            segments = timeline.setdefault(unit, [])
            if segments and segments[-1]["state"] == state:
                segments[-1]["to"] = _iso(ts)
            else:
                segments.append({"state": state, "from": _iso(ts), "to": _iso(ts)})
    return {
        "latest": _snapshot_dict(latest) if latest else None,
        "collector_age_seconds": int((now - beat).total_seconds()) if beat else None,
        "timeline": timeline,
    }


# -- CSV -----------------------------------------------------------------------
def _ist(value):
    if not value:
        return ""
    if isinstance(value, str):
        value = parse_datetime(value)
    return value.astimezone(DISPLAY_TZ).strftime("%d-%m-%Y %H:%M:%S")


# Log text comes from anyone who can send a request (paths, user agents, usernames).
# A cell starting with one of these would run as a formula in a spreadsheet.
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _cell(value):
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return "'" + value
    return value


def csv_response(filename, columns, rows):
    """rows: an iterable of dicts. Times go out in IST; at most CSV_CAP rows."""
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    writer = csv.writer(response)
    writer.writerow(["time_ist" if c == "ts" else c for c in columns])
    written = 0
    for row in rows:
        if written >= CSV_CAP:
            response["X-Truncated"] = "1"
            break
        writer.writerow([_ist(row.get(c)) if c == "ts" else _cell(row.get(c, "")) for c in columns])
        written += 1
    return response
