import logging

from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes

from ..permissions import Privileged
from ..services import faculty_status as service
from ..services.archive import ServiceError

logger = logging.getLogger(__name__)


def _run(fn, *args):
    try:
        return JsonResponse(fn(*args))
    except ServiceError as exc:
        return JsonResponse(exc.payload, status=exc.status)
    except Exception:
        logger.exception("Unhandled error in faculty status service")
        return JsonResponse({"success": False, "message": "An unexpected error occurred."}, status=500)


@api_view(["GET"])
def list_faculty(request):
    return _run(service.list_faculty, request.GET.get("kind", "faculty"))


@api_view(["GET"])
def faculty_history(request):
    return _run(service.history, request.GET.get("username", ""), request.GET.get("kind", "faculty"))


@api_view(["POST"])
@permission_classes(Privileged)
def set_faculty_status(request):
    data = request.data
    return _run(
        service.set_status,
        data.get("username", ""),
        data.get("status", ""),
        data.get("other_text", ""),
        data.get("effective_from", ""),
        data.get("remarks", ""),
        getattr(request.user, "username", ""),
        None,
        data.get("returns_on") or None,
        data.get("kind", "faculty"),
    )


def _operator(request):
    return getattr(request.user, "username", "")


@api_view(["POST"])
@permission_classes(Privileged)
def change_faculty_status(request):
    data = request.data
    return _run(
        service.change_status,
        data.get("usernames") or [],
        data.get("status", ""),
        data.get("other_text", ""),
        data.get("effective_from", ""),
        data.get("remarks", ""),
        _operator(request),
        None,
        data.get("returns_on") or None,
        data.get("kind", "faculty"),
    )


@api_view(["POST"])
@permission_classes(Privileged)
def restore_faculty(request):
    return _run(service.restore, request.data.get("usernames") or [], _operator(request), None,
                request.data.get("kind", "faculty"))


@api_view(["POST"])
@permission_classes(Privileged)
def cancel_faculty_status(request):
    return _run(service.cancel_upcoming, request.data.get("id"), _operator(request), None,
                request.data.get("kind", "faculty"))
