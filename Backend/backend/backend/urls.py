"""
URL configuration for backend project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

import logging

from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.decorators import api_view
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from iam.network import ClientAddressThrottle

# Console logins, for the logs dashboard's Security and Admin activity tabs.
# Never log the password: only the name that was tried.
auth_logger = logging.getLogger("backend.auth")


def _set_auth_cookie(response, token_key):
    response.set_cookie(
        settings.AUTH_COOKIE_NAME,
        token_key,
        max_age=settings.AUTH_COOKIE_MAX_AGE,
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE,
        samesite=settings.AUTH_COOKIE_SAMESITE,
        path=settings.AUTH_COOKIE_PATH,
    )
    return response


class LoginView(ObtainAuthToken):
    """Token login, rate-limited to blunt credential brute-forcing.

    ObtainAuthToken keeps `permission_classes = ()`, so this endpoint stays public;
    we only add a scoped throttle (rate from REST_FRAMEWORK["login"]).

    Each login rotates the token: the old one is deleted and a fresh one issued, so
    expiry is measured from now (see ExpiringTokenAuthentication) and any previously
    leaked token immediately stops working.
    """

    authentication_classes = []
    throttle_classes = [ClientAddressThrottle]
    throttle_scope = "login"

    def post(self, request, *args, **kwargs):
        serializer = self.serializer_class(
            data=request.data, context={"request": request}
        )
        try:
            serializer.is_valid(raise_exception=True)
        except ValidationError:
            attempted = request.data.get("username", "") if hasattr(request.data, "get") else ""
            auth_logger.warning(
                "console login failed",
                extra={"request": request._request, "username": str(attempted or "")[:150],
                       "action": "login_failed"},
            )
            raise
        user = serializer.validated_data["user"]
        auth_logger.info(
            "console login ok",
            extra={"request": request._request, "username": user.get_username(), "action": "login"},
        )
        Token.objects.filter(user=user).delete()
        token = Token.objects.create(user=user)
        # Deliver the token as an httpOnly cookie (browser SPA) AND in the body
        # (API clients/scripts using the Authorization header).
        return _set_auth_cookie(Response({"token": token.key}), token.key)


@api_view(["POST"])
def logout_view(request):
    """Server-side logout: revoke the caller's token and clear the auth cookie."""
    auth_logger.info("console logout", extra={
        "request": request._request, "username": request.user.get_username(), "action": "logout"})
    Token.objects.filter(user=request.user).delete()
    response = Response({"message": "Logged out."})
    response.delete_cookie(
        settings.AUTH_COOKIE_NAME,
        path=settings.AUTH_COOKIE_PATH,
        samesite=settings.AUTH_COOKIE_SAMESITE,
    )
    return response


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("api.urls")),
    # Identity for ERP users (students/faculty/staff). Distinct from
    # the operator console login below, which uses its own pool.
    path("api/iam/", include("iam.urls")),
    path("api/login/", LoginView.as_view(), name="api-login"),
    path("api/logout/", logout_view, name="api-logout"),
]
