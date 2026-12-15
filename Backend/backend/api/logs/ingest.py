"""Store parsed rows once, and keep the grouped issues up to date."""
from django.db import models, transaction

from ..models import LogEvent, LogIssue, RequestLog
from .masking import mask_text, mask_url, path_pattern
from .parse import fingerprint

DB = "system_db"
_ISSUE_LEVELS = {"error", "critical"}


def _fit(model, row):
    """Keep only the model's fields, and trim text to each column's length."""
    out = {}
    for field in model._meta.concrete_fields:
        name = field.attname if field.is_relation else field.name
        if name == "id" or name not in row:
            continue
        value = row[name]
        if isinstance(value, str) and isinstance(field, models.CharField):
            value = value[: field.max_length]
        out[name] = value
    return out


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


def ingest_events(rows):
    """Store new journal rows; group error rows into issues. Returns the number stored."""
    new = _new_only(rows, "source_cursor", LogEvent)
    if not new:
        return 0
    groups = {}
    for row in new:
        row["message"] = mask_text(row.get("message"))
        row["traceback"] = mask_text(row.get("traceback"))
        row["path"] = mask_url(row.get("path") or "")
        if row["path"] and not row.get("path_pattern"):
            row["path_pattern"] = path_pattern(row["path"])
        if row.get("level") in _ISSUE_LEVELS and row.get("kind", "log") == "log":
            fp, culprit, title = fingerprint(row["app"], row.get("exc_type", ""), row["traceback"],
                                             row.get("logger", ""), row["message"])
            groups.setdefault(fp, {"rows": [], "culprit": culprit, "title": title})["rows"].append(row)
    with transaction.atomic(using=DB):
        for fp, group in groups.items():
            issue = _upsert_issue(fp, group)
            for row in group["rows"]:
                row["issue_id"] = issue.pk
        LogEvent.objects.using(DB).bulk_create(
            [LogEvent(**_fit(LogEvent, row)) for row in new], ignore_conflicts=True, batch_size=500)
    return len(new)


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
    if new:
        RequestLog.objects.using(DB).bulk_create(
            [RequestLog(**_fit(RequestLog, row)) for row in new], ignore_conflicts=True, batch_size=500)
    return len(new)
