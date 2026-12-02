"""How service answers become responses of the control API.

- 2xx: passed through (status and body).
- 4xx except 401/403: passed through (e.g. the runner's 409 "a run is active", a 404, a 422), so
  the UI sees the service's own message.
- 401/403 (the control plane's token is wrong: a server configuration problem, not the user's),
  5xx, timeouts, unreachable or unconfigured services: 502 `{detail: "<service>…"}`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from rest_framework import status
from rest_framework.response import Response

from apps.control.clients import ServiceResponse, ServiceUnavailable

_AUTH_STATUSES = (401, 403)


def bad_gateway(message: str) -> Response:
    return Response({"detail": message}, status=status.HTTP_502_BAD_GATEWAY)


def call(fn: Callable[..., ServiceResponse], *args: Any) -> ServiceResponse | Response:
    """Run a client call: the `ServiceResponse` when it is passed through, else a 502 `Response`."""
    try:
        resp = fn(*args)
    except ServiceUnavailable as exc:
        return bad_gateway(str(exc))
    if resp.ok or (400 <= resp.status < 500 and resp.status not in _AUTH_STATUSES):
        return resp
    return bad_gateway(resp.error_message())


def relay(result: ServiceResponse | Response) -> Response:
    if isinstance(result, Response):
        return result
    return Response(result.body, status=result.status)
