import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "control.settings")
os.environ.setdefault("CHANNEL_LAYER", "memory")
django.setup()


import httpx  # noqa: E402
import pytest  # noqa: E402
from asgiref.sync import async_to_sync  # noqa: E402
from channels.layers import get_channel_layer  # noqa: E402
from django.contrib.auth.models import User  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.control import clients  # noqa: E402
from apps.incidents.consumers import CONTROL_GROUP, GROUP  # noqa: E402

BRAIN_TOKEN = "brain-test-token"  # noqa: S105
RUNNER_TOKEN = "runner-test-token"  # noqa: S105
ACTUATOR_READ_TOKEN = "actuator-read-test-token"  # noqa: S105


@pytest.fixture
def client_logged_in(db: None) -> APIClient:
    user = User.objects.create_user("dmytro", password="correct-horse-battery")
    c = APIClient()
    c.force_authenticate(user)
    return c


@dataclass
class FakeServices:
    """Routes `(method, path)` to handlers; records every request."""

    routes: dict[tuple[str, str], Callable[[httpx.Request], httpx.Response]] = field(default_factory=dict)
    calls: list[httpx.Request] = field(default_factory=list)

    def on(self, method: str, path: str, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.routes[(method, path)] = handler

    def reply(self, method: str, path: str, status: int, body: Any) -> None:
        self.on(method, path, lambda _req: httpx.Response(status, json=body))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        handler = self.routes.get((request.method, request.url.path))
        if handler is None:
            return httpx.Response(404, json={"detail": "no route in test"})
        return handler(request)

    def bodies(self, path: str) -> list[Any]:
        return [json.loads(r.content) for r in self.calls if r.url.path == path and r.content]


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[FakeServices]:
    settings.ACTUATOR_READ_TOKEN = ACTUATOR_READ_TOKEN
    settings.BRAIN_TOKEN = BRAIN_TOKEN
    settings.RUNNER_TOKEN = RUNNER_TOKEN
    fake = FakeServices()
    monkeypatch.setattr(clients, "TRANSPORT", httpx.MockTransport(fake))
    yield fake


@pytest.fixture
def staff(db: Any) -> APIClient:
    user = User.objects.create_user("admin", password="correct-horse-battery", is_staff=True)
    c = APIClient()
    c.force_authenticate(user)
    return c


@pytest.fixture
def plain_user(db: Any) -> APIClient:
    user = User.objects.create_user("viewer", password="correct-horse-battery")
    c = APIClient()
    c.force_authenticate(user)
    return c


def bearer(token: str) -> APIClient:
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return c


@pytest.fixture
def events() -> Callable[[], dict[str, Any]]:
    """Subscribe a channel like a staff socket (both groups); returns a receiver of the next payload."""
    layer = get_channel_layer()
    channel = async_to_sync(layer.new_channel)()
    async_to_sync(layer.group_add)(GROUP, channel)
    async_to_sync(layer.group_add)(CONTROL_GROUP, channel)

    def receive() -> dict[str, Any]:
        msg = async_to_sync(layer.receive)(channel)
        assert msg["type"] == "broadcast"
        return msg["payload"]  # type: ignore[no-any-return]

    return receive
