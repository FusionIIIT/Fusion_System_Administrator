"""Store parsed rows once, and keep the grouped issues up to date."""
import datetime
import logging

from django.db import InterfaceError, OperationalError, models, transaction

from ..models import LogEvent, LogIssue, RequestLog, UserAction
from .masking import mask_text, mask_url, path_pattern
from .parse import fingerprint

DB = "system_db"
# The database being unreachable is not a bad line: let the collector retry the batch.
_DB_DOWN = (OperationalError, InterfaceError)
_ISSUE_LEVELS = {"error", "critical"}
# Django's own "Internal Server Error: /path" line for a 500 the view already logged.
_SERVER_ERROR_LOGGER = "django.request"
_LINK_WINDOW = datetime.timedelta(minutes=10)

logger = logging.getLogger(__name__)


def _fit(model, row):
    """Keep only the model's fields, and trim text to each column's length."""
    out = {}
    for field in model._meta.concrete_fields:
        name = field.attname if field.is_relation else field.name
        if name == "id" or name not in row:
            continue
        value = row[name]
        if isinstance(value, str):
            value = value.replace("\x00", "")  # Postgres text cannot hold NUL
            if isinstance(field, models.CharField):
                value = value[: field.max_length]
        out[name] = value
    return out


def _strip_nul(row):
    """Postgres text cannot hold NUL, and one refused row would hold up its whole batch."""
    for key, value in row.items():
        if isinstance(value, str) and "\x00" in value:
            row[key] = value.replace("\x00", "")


def _new_only(rows, key, model):
    rows = [r for r in rows if r]
    seen, unique = set(), []
    for row in rows:
        if row[key] not in seen:
            seen.add(row[key])
            unique.append(row)
    existing = set()
    keys = [r[key] for r in unique]
    for start in range(0, len(keys), 500):
        existing.update(model.objects.using(DB).filter(**{f"{key}__in": keys[start:start + 500]})
                        .values_list(key, flat=True))
    return [r for r in unique if r[key] not in existing]


def _store_row_by_row(store, rows, what):
    """A batch the database refused: store what it accepts, skip and count the rest,
    so one bad line never stops the source."""
    stored = skipped = 0
    for row in rows:
        try:
            stored += store([row])
        except _DB_DOWN:
            raise
        except Exception as exc:
            skipped += 1
            # Type only: the message may carry the very text the database refused.
            logger.warning("Skipped a %s line the database refused (%s)", what, type(exc).__name__)
    if skipped:
        logger.warning("Stored %d %s lines, skipped %d", stored, what, skipped)
    return stored


def _is_log_line(row):
    """Whether a row also belongs in LogEvent. Action lines are User activity only,
    except warnings (failed logins: Security tab) and console logins (Admin activity)."""
    if not row.get("action"):
        return True
    return row.get("logger") == "backend.auth" or row.get("level") not in ("debug", "info")


def ingest_events(rows):
    """Store new journal rows; group error rows into issues; route action lines to
    UserAction. Returns the number of log lines stored."""
    rows = [r for r in rows if r]
    ingest_actions([r for r in rows if r.get("action")])
    return _ingest_log_lines([r for r in rows if _is_log_line(r)])


def ingest_actions(rows):
    """Store new User activity rows (logins, failed logins, logouts, writes)."""
    new = _new_only(rows, "source_cursor", UserAction)
    if not new:
        return 0
    objs = []
    for row in new:
        _strip_nul(row)
        values = dict(row, kind=row["action"], path=mask_url(row.get("path") or ""))
        if values["path"] and not values.get("path_pattern"):
            values["path_pattern"] = path_pattern(values["path"])
        objs.append(UserAction(**_fit(UserAction, values)))
    UserAction.objects.using(DB).bulk_create(objs, ignore_conflicts=True, batch_size=500)
    return len(objs)


def _ingest_log_lines(rows):
    new = _new_only(rows, "source_cursor", LogEvent)
    if not new:
        return 0
    try:
        return _store_events(new)
    except _DB_DOWN:
        raise
    except Exception:
        return _store_row_by_row(_store_events, new, "journal")


def _is_handled_server_error(row):
    return (row.get("logger") == _SERVER_ERROR_LOGGER and not row.get("traceback")
            and bool(row.get("request_id")))


def _store_events(new):
    groups, server_errors = {}, []
    for row in new:
        _strip_nul(row)  # before grouping too: issue titles come from the same text
        row["message"] = mask_text(row.get("message"))
        row["traceback"] = mask_text(row.get("traceback"))
        row["path"] = mask_url(row.get("path") or "")
        if row["path"] and not row.get("path_pattern"):
            row["path_pattern"] = path_pattern(row["path"])
        if row.get("level") in _ISSUE_LEVELS and row.get("kind", "log") == "log":
            if _is_handled_server_error(row):
                server_errors.append(row)  # joins its request's traceback issue if there is one
            else:
                _add_to_group(groups, row)
    with transaction.atomic(using=DB):
        for fp, group in groups.items():
            issue = _upsert_issue(fp, group)
            for row in group["rows"]:
                row["issue_id"] = issue.pk
        _link_server_errors(server_errors, groups)
        LogEvent.objects.using(DB).bulk_create(
            [LogEvent(**_fit(LogEvent, row)) for row in new], ignore_conflicts=True, batch_size=500)
    return len(new)


def _add_to_group(groups, row):
    fp, culprit, title = fingerprint(row["app"], row.get("exc_type", ""), row["traceback"],
                                     row.get("logger", ""), row["message"])
    groups.setdefault(fp, {"rows": [], "culprit": culprit, "title": title})["rows"].append(row)


def _link_server_errors(server_errors, groups):
    """Django logs "Internal Server Error: /path" after a view logged the exception itself.
    That is the same error: attach it to the traceback's issue without counting it again.
    A 500 nobody logged keeps its own issue (the page notes it has no traceback)."""
    if not server_errors:
        return
    by_request = {}
    for group in groups.values():
        for row in group["rows"]:
            if row.get("traceback") and row.get("request_id"):
                by_request.setdefault(row["request_id"], row["issue_id"])
    wanted = {r["request_id"] for r in server_errors} - set(by_request)
    if wanted:
        since = min(r["ts"] for r in server_errors) - _LINK_WINDOW
        earlier = (LogEvent.objects.using(DB).filter(request_id__in=wanted, ts__gte=since, issue__isnull=False)
                   .exclude(traceback="").values_list("request_id", "issue_id"))
        for request_id, issue_id in earlier:
            by_request.setdefault(request_id, issue_id)
    unlinked = {}
    for row in server_errors:
        if row["request_id"] in by_request:
            row["issue_id"] = by_request[row["request_id"]]
        else:
            _add_to_group(unlinked, row)
    for fp, group in unlinked.items():
        issue = _upsert_issue(fp, group)
        for row in group["rows"]:
            row["issue_id"] = issue.pk


def _upsert_issue(fp, group):
    rows = group["rows"]
    first = min(r["ts"] for r in rows)
    last = max(r["ts"] for r in rows)
    issue = LogIssue.objects.using(DB).select_for_update().filter(fingerprint=fp).first()
    if issue is None:
        sample = rows[0]
        return LogIssue.objects.using(DB).create(
            fingerprint=fp, app=sample["app"], exc_type=sample.get("exc_type", "")[:200],
            title=group["title"], culprit=group["culprit"], first_seen=first, last_seen=last,
            count=len(rows),
        )
    issue.count += len(rows)
    issue.first_seen = min(issue.first_seen, first)
    issue.last_seen = max(issue.last_seen, last)
    # A regression: it happened again after someone marked it fixed.
    if issue.status == "resolved" and (issue.resolved_at is None or last > issue.resolved_at):
        issue.status = "open"
        issue.resolved_at = None
    issue.save(using=DB)
    return issue


def ingest_requests(rows):
    """Store new nginx rows. Returns the number stored."""
    new = _new_only(rows, "line_key", RequestLog)
    if not new:
        return 0
    try:
        return _store_requests(new)
    except _DB_DOWN:
        raise
    except Exception:
        return _store_row_by_row(_store_requests, new, "nginx")


def _store_requests(new):
    with transaction.atomic(using=DB):
        RequestLog.objects.using(DB).bulk_create(
            [RequestLog(**_fit(RequestLog, row)) for row in new], ignore_conflicts=True, batch_size=500)
    return len(new)
