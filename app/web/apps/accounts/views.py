"""Session login for the SPA (single admin now; roles are a startup-plan item).

Services (runner / brain / actuator) authenticate with DRF tokens created via
`manage.py drf_create_token <user>`.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import authenticate, login, logout
from django.http import HttpRequest, JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.http import require_GET, require_POST
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response


@require_GET
def csrf_view(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"csrfToken": get_token(request)})


@api_view(["POST"])
@permission_classes([AllowAny])
def login_view(request: Request) -> Response:
    body: Any = request.data
    creds = body if isinstance(body, dict) else {}
    user = authenticate(request, username=creds.get("username"), password=creds.get("password"))
    if user is None:
        return Response({"detail": "invalid credentials"}, status=401)
    login(request._request, user)
    return Response({"username": user.get_username(), "is_staff": user.is_staff})


@require_POST
def logout_view(request: HttpRequest) -> JsonResponse:
    logout(request)
    return JsonResponse({"ok": True})


@api_view(["GET"])
def me_view(request: Request) -> Response:
    return Response({"username": request.user.get_username(), "is_staff": request.user.is_staff})
