"""Tag the System Admin's ERP writes with the operator, and log each write.

The data-change audit trigger (ops/audit.sql) reads fusion.actor, fusion.role,
fusion.role_verified and fusion.request_id from the ERP connection. For the
length of one write request by a logged-in operator this middleware sets them
(role "System Admin"), then clears them. role_history.acting_as still works
inside a request: it sets fusion.actor for its transaction and restores this value.

It also writes one JSON line (logger api.audit) per such write, for the Logs
page's User activity tab. Never the body. Nothing here may break a request.
"""
import logging

from django.conf import settings
from django.db import connections

logger = logging.getLogger("api.audit")
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
KEYS = ("fusion.actor", "fusion.role", "fusion.role_verified", "fusion.request_id")
ROLE = "System Admin"
# Log in and log out write their own action lines (backend.auth); a login tried while an
# old auth cookie is still sent must not be logged as a write by that operator.
OWN_LINES = {"api-login", "api-logout"}


def _has_own_line(request):
    from django.urls import Resolver404, resolve

    try:
        return resolve(request.path_info).url_name in OWN_LINES
    except Resolver404:
        return False


def _operator(request):
    """The operator behind this request's token (auth cookie, or Authorization: Token header)."""
    key = request.COOKIES.get(getattr(settings, "AUTH_COOKIE_NAME", "auth_token"))
    if not key:
        parts = request.META.get("HTTP_AUTHORIZATION", "").split()
        if len(parts) == 2 and parts[0].lower() == "token":
            key = parts[1]
    if not key:
        return None
    from rest_framework.authtoken.models import Token

    token = Token.objects.select_related("user").filter(key=key).first()
    return token.user if token else None


def _set(values):
    conn = connections["default"]
    if conn.vendor != "postgresql":
        return
    with conn.cursor() as cursor:
        cursor.execute("SELECT " + ", ".join("set_config(%s, %s, false)" for _ in KEYS),
                       [item for pair in zip(KEYS, values) for item in pair])


class AuditMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method not in WRITE_METHODS or _has_own_line(request):
            return self.get_response(request)
        actor, tagged = "", False
        try:
            user = _operator(request)
            actor = user.get_username() if user is not None else ""
            if actor:
                _set([actor, ROLE, "true", (request.META.get("HTTP_X_REQUEST_ID") or "")[:64]])
                tagged = True
        except Exception:
            logger.warning("Audit context not set", exc_info=True)
        status = 500
        try:
            response = self.get_response(request)
            status = response.status_code
            return response
        finally:
            if tagged:
                try:
                    _set(["", "", "", ""])
                except Exception:
                    logger.warning("Audit context not cleared", exc_info=True)
            if actor:  # anonymous writes (the login form) are covered by backend.auth lines
                try:
                    logger.info("write", extra={
                        "request": request, "status_code": status, "action": "write",
                        "role": ROLE, "role_verified": True, "username": actor,
                    })
                except Exception:
                    pass
