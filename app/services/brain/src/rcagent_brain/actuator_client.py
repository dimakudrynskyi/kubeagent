"""Client of the actuator HTTP API (`rcagent_actuator.app`): the brain's only path to a cluster write.

- `submit(req)`: `POST /actions` and wait until the record is terminal (done, failed, refused,
  rolled_back). The POST is synchronous on the actuator (restart up to 120 s per pod, rollback up
  to 300 s), so its read timeout is `submit_timeout_s` (≥ 10 min). The key `(incident_id, seq)` is
  idempotent, so after a timeout or a dropped connection the same request is re-POSTed: the actuator
  returns the stored record (never executes twice), possibly still non-terminal, and the client then
  polls `GET /actions/{id}` until it is terminal (`poll_timeout_s`). 5xx answers are retried the same
  way; other 4xx are errors (`ActuatorError`).
- `rollback(action_id)`: `POST /actions/{id}/rollback` (idempotent: a repeated call returns the
  stored RollbackRecord). 409 (no undo, or the action is not done/failed) → `RollbackRefused`.
- `get_action`, `kill_switch`: reads.

`ActuatorUnavailable` = the actuator could not be reached (after the retries) or the action did not
become terminal in time; the outcome of the action is then unknown to the brain.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx

from rcagent_core.logging import get_logger
from rcagent_core.schemas import ActionRecord, ActionRequest, RollbackRecord

log = get_logger(__name__)

# Mirror `rcagent_actuator.ERR_KILL_SWITCH` / `ERR_BEFORE_UNAVAILABLE` (the brain does not import the
# actuator package; a test asserts the values are equal).
ERR_KILL_SWITCH = "kill_switch:"
ERR_BEFORE_UNAVAILABLE = "before_unavailable:"
TERMINAL_STATES: frozenset[str] = frozenset({"done", "failed", "refused", "rolled_back"})


class ActuatorError(Exception):
    """The actuator answered with an error that retrying cannot fix (401, 404, 422, ...)."""


class ActuatorUnavailable(ActuatorError):  # noqa: N818 - mirrors LLMUnavailable
    """The actuator is unreachable after the retries, or an action did not become terminal in time."""


class RollbackRefused(ActuatorError):  # noqa: N818
    """409 on rollback: the action has no undo or is not in a rollbackable state."""


class ActuatorAPI(Protocol):
    def submit(self, req: ActionRequest) -> ActionRecord: ...

    def get_action(self, action_id: str) -> ActionRecord: ...

    def rollback(self, action_id: str) -> RollbackRecord: ...

    def kill_switch(self) -> dict[str, Any]: ...


def _detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:300]
    if isinstance(body, dict) and "detail" in body:
        return str(body["detail"])[:300]
    return str(body)[:300]


class ActuatorClient:
    def __init__(
        self,
        base_url: str,
        token: str | None,
        *,
        submit_timeout_s: float = 660.0,
        timeout_s: float = 15.0,
        retries: int = 3,
        retry_delay_s: float = 2.0,
        poll_interval_s: float = 5.0,
        poll_timeout_s: float = 900.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout_s, transport=transport
        )
        self.submit_timeout_s = submit_timeout_s
        self.retries = max(1, retries)
        self.retry_delay_s = retry_delay_s
        self.poll_interval_s = poll_interval_s
        self.poll_timeout_s = poll_timeout_s
        self._sleep = sleep
        self._monotonic = monotonic

    def close(self) -> None:
        self._http.close()

    def _request(
        self, method: str, path: str, *, json: Any = None, timeout: float | None = None
    ) -> httpx.Response:
        """Send with retries on transport errors and 5xx; returns the first non-5xx response."""
        failure = ""
        for attempt in range(1, self.retries + 1):
            try:
                kwargs: dict[str, Any] = {"json": json} if json is not None else {}
                if timeout is not None:
                    kwargs["timeout"] = timeout
                resp = self._http.request(method, path, **kwargs)
            except httpx.TransportError as exc:
                failure = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code < 500:
                    return resp
                failure = f"HTTP {resp.status_code}: {_detail(resp)}"
            log.warning("actuator_retry", method=method, path=path, attempt=attempt, error=failure)
            if attempt < self.retries:
                self._sleep(self.retry_delay_s * attempt)
        raise ActuatorUnavailable(f"{method} {path}: {failure}")

    def submit(self, req: ActionRequest) -> ActionRecord:
        resp = self._request(
            "POST", "/actions", json=req.model_dump(mode="json"), timeout=self.submit_timeout_s
        )
        if resp.status_code not in (200, 201):
            raise ActuatorError(f"POST /actions: HTTP {resp.status_code}: {_detail(resp)}")
        rec = ActionRecord.model_validate(resp.json())
        return self._await_terminal(rec)

    def _await_terminal(self, rec: ActionRecord) -> ActionRecord:
        deadline = self._monotonic() + self.poll_timeout_s
        while rec.state not in TERMINAL_STATES:
            if self._monotonic() >= deadline:
                raise ActuatorUnavailable(
                    f"action {rec.action_id} still {rec.state} after {self.poll_timeout_s:g} s"
                )
            self._sleep(self.poll_interval_s)
            try:
                rec = self.get_action(rec.action_id)
            except ActuatorUnavailable as exc:
                log.warning("actuator_poll_failed", action_id=rec.action_id, error=str(exc))
        return rec

    def get_action(self, action_id: str) -> ActionRecord:
        resp = self._request("GET", f"/actions/{action_id}")
        if resp.status_code != 200:
            raise ActuatorError(f"GET /actions/{action_id}: HTTP {resp.status_code}: {_detail(resp)}")
        return ActionRecord.model_validate(resp.json())

    def rollback(self, action_id: str) -> RollbackRecord:
        resp = self._request("POST", f"/actions/{action_id}/rollback", timeout=self.submit_timeout_s)
        if resp.status_code == 409:
            raise RollbackRefused(_detail(resp))
        if resp.status_code != 200:
            raise ActuatorError(
                f"POST /actions/{action_id}/rollback: HTTP {resp.status_code}: {_detail(resp)}"
            )
        return RollbackRecord.model_validate(resp.json())

    def kill_switch(self) -> dict[str, Any]:
        resp = self._request("GET", "/kill-switch")
        if resp.status_code != 200:
            raise ActuatorError(f"GET /kill-switch: HTTP {resp.status_code}: {_detail(resp)}")
        body: dict[str, Any] = resp.json()
        return body
