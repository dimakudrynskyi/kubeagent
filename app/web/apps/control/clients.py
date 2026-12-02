"""Typed HTTP clients of the Stage 3 services (actuator, brain, runner).

Each call returns a `ServiceResponse` (status + parsed body) and never raises on an HTTP status, so
views decide what to pass through (e.g. the runner's 409) and what becomes a 502. Transport
failures (connection refused, timeout) and a missing token raise `ServiceUnavailable`. Bearer tokens
come from the environment via settings and never appear in responses or logs.

Tests swap the transport through `TRANSPORT` (an `httpx.MockTransport`); nothing here opens a
connection at import time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx
from django.conf import settings

# Test hook: when set, every client uses this transport instead of the network.
TRANSPORT: httpx.BaseTransport | None = None

ACTUATOR_TIMEOUT_S = 5.0  # only reads and the kill switch go through Django; no action execution
BRAIN_TIMEOUT_S = 15.0  # approve/reject record the decision; the brain executes asynchronously
RUNNER_TIMEOUT_S = 10.0  # POST /runs starts the run in the background and answers at once


class ServiceUnavailable(Exception):  # noqa: N818 - reads as an HTTP condition at call sites
    """The service could not be asked (not configured, unreachable, timed out)."""

    def __init__(self, service: str, message: str) -> None:
        super().__init__(f"{service}: {message}")
        self.service = service


@dataclass(frozen=True)
class ServiceResponse:
    service: str
    status: int
    body: Any  # parsed JSON, or {"detail": <text>} when the body is not JSON

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def error_message(self) -> str:
        detail = self.body.get("detail") if isinstance(self.body, dict) else None
        text = detail if detail is not None else self.body
        return f"{self.service} answered HTTP {self.status}: {str(text)[:500]}"


class _ServiceClient:
    service = "service"

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout_s: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s
        self.transport = transport

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> ServiceResponse:
        if not self.token:
            raise ServiceUnavailable(self.service, "token is not configured on the control plane")
        try:
            with httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout_s,
                transport=self.transport,
                headers={"Authorization": f"Bearer {self.token}"},
                trust_env=False,  # no proxy / netrc from the environment: the token goes only here
            ) as client:
                resp = client.request(method, path, json=json, params=params)
        except httpx.TimeoutException as exc:
            raise ServiceUnavailable(
                self.service, f"no answer within {self.timeout_s:g} s ({type(exc).__name__})"
            ) from None
        except httpx.HTTPError as exc:
            raise ServiceUnavailable(self.service, f"unreachable ({type(exc).__name__}: {exc})") from None
        try:
            body: Any = resp.json()
        except ValueError:
            body = {"detail": resp.text[:1000]}
        return ServiceResponse(self.service, resp.status_code, body)


class ActuatorClient(_ServiceClient):
    """Read token only: lists actions and reads/sets the kill switch; never POST /actions or rollback."""

    service = "actuator"

    def list_actions(
        self, *, since: datetime | None = None, incident_id: str | None = None, limit: int = 500
    ) -> ServiceResponse:
        params: dict[str, Any] = {"limit": limit}
        if since is not None:
            params["since"] = since.isoformat()
        if incident_id is not None:
            params["incident_id"] = incident_id
        return self._request("GET", "/actions", params=params)

    def get_kill_switch(self) -> ServiceResponse:
        return self._request("GET", "/kill-switch")

    def set_kill_switch(self, enabled: bool, reason: str, changed_by: str) -> ServiceResponse:
        return self._request(
            "POST", "/kill-switch", json={"enabled": enabled, "reason": reason, "changed_by": changed_by}
        )


class BrainClient(_ServiceClient):
    service = "brain"

    def approve(
        self, run_id: str, decided_by: str, reason: str, decision_seq: int, approval_id: int
    ) -> ServiceResponse:
        return self._decide(
            "approve", run_id, decided_by, reason, decision_seq=decision_seq, approval_id=approval_id
        )

    def reject(
        self, run_id: str, decided_by: str, reason: str, decision_seq: int, approval_id: int
    ) -> ServiceResponse:
        return self._decide(
            "reject", run_id, decided_by, reason, decision_seq=decision_seq, approval_id=approval_id
        )

    def _decide(
        self, verb: str, run_id: str, decided_by: str, reason: str, *, decision_seq: int, approval_id: int
    ) -> ServiceResponse:
        body = {
            "decided_by": decided_by,
            "reason": reason,
            "decision_seq": decision_seq,
            "approval_id": approval_id,
        }
        return self._request("POST", f"/incidents/{quote(run_id, safe='')}/{verb}", json=body)

    def status(self, run_id: str) -> ServiceResponse:
        return self._request("GET", f"/incidents/{quote(run_id, safe='')}/status")

    def budget(self) -> ServiceResponse:
        return self._request("GET", "/budget")


class RunnerClient(_ServiceClient):
    service = "runner"

    def start_run(self, scenario_id: str, configuration: str, llm: str | None, mode: str) -> ServiceResponse:
        return self._request(
            "POST",
            "/runs",
            json={"scenario_id": scenario_id, "configuration": configuration, "llm": llm, "mode": mode},
        )

    def get_run(self, run_id: str) -> ServiceResponse:
        return self._request("GET", f"/runs/{quote(run_id, safe='')}")

    def cleanup(self) -> ServiceResponse:
        return self._request("POST", "/cleanup")

    def status(self) -> ServiceResponse:
        return self._request("GET", "/status")


def actuator_client() -> ActuatorClient:
    return ActuatorClient(settings.ACTUATOR_URL, settings.ACTUATOR_READ_TOKEN, ACTUATOR_TIMEOUT_S, TRANSPORT)


def brain_client() -> BrainClient:
    return BrainClient(settings.BRAIN_URL, settings.BRAIN_TOKEN, BRAIN_TIMEOUT_S, TRANSPORT)


def runner_client() -> RunnerClient:
    return RunnerClient(settings.RUNNER_URL, settings.RUNNER_TOKEN, RUNNER_TIMEOUT_S, TRANSPORT)
