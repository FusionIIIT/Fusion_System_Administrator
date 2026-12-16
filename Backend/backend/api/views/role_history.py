import datetime
import logging

from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from ..permissions import Privileged

from ..services import role_history as service

logger = logging.getLogger(__name__)


def _bad(message):
    return JsonResponse({"success": False, "message": message}, status=400)


def _date(value, label):
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{label} must be a date (YYYY-MM-DD).")


@api_view(["GET"])
@permission_classes(Privileged)   # staff only, like the other role pages
def list_role_history(request):
    params = request.GET
    state = params.get("state", "all") or "all"
    if state not in service.STATES:
        return _bad("State must be all, holding or removed.")
    try:
        date_from = _date(params.get("from"), "From")
        date_to = _date(params.get("to"), "To")
    except ValueError as exc:
        return _bad(str(exc))
    if date_from and date_to and date_from > date_to:
        return _bad("From must be on or before To.")
    try:
        return JsonResponse(service.periods(
            person=params.get("person", ""),
            role=params.get("role", ""),
            state=state,
            date_from=date_from,
            date_to=date_to,
            include_students=params.get("include_students", "").lower() in ("1", "true", "yes"),
        ))
    except Exception:
        logger.exception("Role history failed")
        return JsonResponse({"success": False, "message": "Could not load role history."}, status=500)
