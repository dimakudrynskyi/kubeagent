"""Service → control plane authentication: `Authorization: Bearer <token>` with a service token.

The brain and the runner call back with the same tokens Django uses to call them (`BRAIN_TOKEN`,
`RUNNER_TOKEN`). The match is constant-time; an empty token configured on the server never matches.
"""

from __future__ import annotations

import hmac
from typing import Any

from django.conf import settings
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import BasePermission
from rest_framework.request import Request


def service_of(request: Request, services: tuple[str, ...]) -> str | None:
    """Which of `services` ("brain", "runner") the bearer token belongs to, or None."""
    header = request.META.get("HTTP_AUTHORIZATION", "")
    scheme, _, presented = header.partition(" ")
    if scheme.lower() != "bearer" or not presented:
        return None
    for name in services:
        expected = getattr(settings, f"{name.upper()}_TOKEN", "")
        if expected and hmac.compare_digest(presented.strip().encode(), expected.encode()):
            return name
    return None


class BearerChallenge(BaseAuthentication):
    """Authenticates nobody (the permission classes check the token); it only makes a missing or
    wrong token answer 401 with `WWW-Authenticate: Bearer` instead of 403."""

    def authenticate(self, request: Request) -> None:
        return None

    def authenticate_header(self, request: Request) -> str:
        return 'Bearer realm="control"'


class _ServiceToken(BasePermission):
    services: tuple[str, ...] = ()
    message = "service bearer token required"

    def has_permission(self, request: Request, view: Any) -> bool:
        return service_of(request, self.services) is not None


class BrainToken(_ServiceToken):
    services = ("brain",)


class BrainOrRunnerToken(_ServiceToken):
    services = ("brain", "runner")
