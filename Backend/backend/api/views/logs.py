"""The Logs page's API. Staff only; read-only except an issue's status."""
import functools
import logging

from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from ..logs import audit_queries as aq
from ..logs import queries as q
from ..models import LogIssue
from ..permissions import Privileged

logger = logging.getLogger(__name__)

EVENT_COLUMNS = ["ts", "app", "level", "kind", "unit", "logger", "message", "method", "path", "status",
                 "user", "ip", "request_id", "exc_type", "issue_id"]
REQUEST_COLUMNS = ["ts", "app", "method", "path", "status", "request_time_ms", "upstream_time_ms", "bytes",
                   "ip", "forwarded_for", "user_agent", "referer", "request_id", "probe"]
ISSUE_COLUMNS = ["id", "app", "status", "exc_type", "title", "culprit", "count", "count_in_range",
                 "users_hit", "first_seen", "last_seen"]
ACTIVITY_COLUMNS = ["ts", "kind", "actor", "action", "target", "detail"]


def _bad(message, status=400):
    return JsonResponse({"success": False, "message": message}, status=status)


def logs_view(methods=("GET",)):
    """Staff only; 400 on bad filters; a logged 500 with a plain message otherwise."""
    def wrap(func):
        @api_view(list(methods))
        @permission_classes(Privileged)
        @functools.wraps(func)
        def view(request, *args, **kwargs):
            try:
                return func(request, *args, **kwargs)
            except q.BadParams as exc:
                return _bad(str(exc))
            except Exception:
                logger.exception("Logs page request failed: %s", func.__name__)
                return _bad("Could not load logs.", status=500)
        return view
    return wrap


def _page(f, qs, convert):
    total = qs.count()
    rows = qs[(f.page - 1) * f.page_size: f.page * f.page_size]
    return {"count": total, "page": f.page, "page_size": f.page_size, "results": [convert(r) for r in rows]}


@logs_view()
def overview(request):
    return JsonResponse(q.overview(q.Filters(request.GET)))


@logs_view()
def issue_list(request):
    params = request.GET.copy()
    # "status" here is the issue's status (open/resolved/ignored/all), not an HTTP code.
    status = params.pop("status", ["open"])[-1] or "open"
    if status not in ("open", "resolved", "ignored", "all"):
        raise q.BadParams("Status must be open, resolved, ignored or all.")
    sort = params.get("sort") or "last_seen"
    if sort not in ("frequent", "newest", "last_seen"):
        raise q.BadParams("Sort must be frequent, newest or last_seen.")
    f = q.Filters(params)
    if f.csv:
        f.page, f.page_size = 1, q.CSV_CAP
        return q.csv_response("issues.csv", ISSUE_COLUMNS, q.issues(f, status, sort)["results"])
    return JsonResponse(q.issues(f, status, sort))


@logs_view()
def issue_detail(request, pk):
    issue = LogIssue.objects.using(q.DB).filter(pk=pk).first()
    if issue is None:
        return _bad("No such issue.", status=404)
    return JsonResponse(q.issue_detail(issue))


@logs_view(methods=("POST",))
def issue_status(request, pk):
    status = request.data.get("status")
    if status not in ("open", "resolved", "ignored"):
        return _bad("Status must be open, resolved or ignored.")
    issue = LogIssue.objects.using(q.DB).filter(pk=pk).first()
    if issue is None:
        return _bad("No such issue.", status=404)
    return JsonResponse({"success": True, "issue": q.set_issue_status(issue, status, request.user.get_username())})


@logs_view()
def event_list(request):
    f = q.Filters(request.GET)
    qs = q.events(f).order_by("-ts", "-id")
    if f.csv:
        return q.csv_response("events.csv", EVENT_COLUMNS, (q.event_dict(e) for e in qs.iterator()))
    return JsonResponse(_page(f, qs, q.event_dict))


@logs_view()
def request_list(request):
    f = q.Filters(request.GET)
    qs = q.requests(f).order_by("-ts", "-id")
    if f.csv:
        return q.csv_response("requests.csv", REQUEST_COLUMNS, (q.request_dict(r) for r in qs.iterator()))
    data = _page(f, qs, q.request_dict)
    data["summary"] = q.request_summary(f)
    return JsonResponse(data)


@logs_view()
def security(request):
    return JsonResponse(q.security(q.Filters(request.GET)))


@logs_view()
def activity(request):
    f = q.Filters(request.GET)
    kind = request.GET.get("kind", "")
    if kind and any(k not in q.ACTIVITY_KINDS for k in kind.split(",")):
        raise q.BadParams("Unknown activity kind.")
    items = q.activity(f, kind=kind, actor=request.GET.get("actor", "").strip())
    if f.csv:
        return q.csv_response("activity.csv", ACTIVITY_COLUMNS, items)
    start = (f.page - 1) * f.page_size
    return JsonResponse({"count": len(items), "page": f.page, "page_size": f.page_size,
                         "results": items[start:start + f.page_size]})


@logs_view()
def tail(request):
    f = q.Filters(request.GET)
    return JsonResponse(q.tail(f, q.parse_cursor(request.GET.get("after"))))


@logs_view()
def health(request):
    return JsonResponse(q.health())


# --- User activity tab (api/logs/audit_queries.py) ---------------------------
@logs_view()
def activity_users(request):
    f = q.Filters(request.GET)
    qs = aq.actions(f, request.GET).order_by("-ts", "-id")
    if f.csv:
        return q.csv_response("user-activity.csv", aq.USER_COLUMNS, aq.action_rows(qs[:q.CSV_CAP]))
    data = _page(f, qs, lambda r: r)
    data["results"] = aq.action_rows(data["results"])
    data["summary"] = aq.action_summary(qs)
    return JsonResponse(data)


@logs_view()
def activity_person(request):
    f = q.Filters(request.GET)
    return JsonResponse(aq.person(f, (request.GET.get("user") or "").strip()))


@logs_view()
def change_list(request):
    f = q.Filters(request.GET)
    qs = aq.changes(f, request.GET).order_by("-at", "-id")
    if f.csv:
        return q.csv_response("data-changes.csv", aq.CHANGE_COLUMNS, aq.change_rows(qs[:q.CSV_CAP]))
    data = _page(f, qs, lambda r: r)
    data["results"] = aq.change_rows(data["results"])
    return JsonResponse(data)


@logs_view()
def record_history(request):
    rows = aq.change_rows(aq.record_history(request.GET))
    return JsonResponse({"count": len(rows), "results": rows})


@logs_view()
def audit_health(request):
    return JsonResponse(aq.audit_health())
