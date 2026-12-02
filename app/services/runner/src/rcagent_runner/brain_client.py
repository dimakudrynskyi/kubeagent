"""How the runner reaches the brain (remediation, steps 4-9 of ARCHITECTURE.md §5).

- `InProcessBrain` (default): calls `rcagent_brain.orchestrator.remediate` in the runner's thread with
  the runner's own stage store (`<app>/.dev/runner-brain.db`, or `BRAIN_DB`) and the runner's own
  telemetry clients (brain-ro kubeconfig for the agent's read-only tools). Modes auto and dry-run.
- `HttpBrain`: `POST {BRAIN_URL}/incidents/{run_id}/remediate` (Bearer `BRAIN_TOKEN`). Required for
  mode human-approve (approvals reach the brain service over HTTP). The call is synchronous on the
  brain (up to its remediation timeout, 1800 s, plus one stage in progress), so the read timeout is
  36 min. A 202 (the run is
  already being driven, e.g. after a dropped connection) or a 503 (brain shutting down; it resumes
  the run at its next start) is followed by polling `GET /incidents/{run_id}/status` until the
  stage is `done`, then the POST is repeated, which returns the stored result (idempotent).
- `FakeBrainClient`: tests; returns a scripted `RemediateResult` and records the requests.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx

from rcagent_brain.deps import BrainDeps
from rcagent_brain.models import RemediateRequest, RemediateResult
from rcagent_brain.orchestrator import Orchestrator, remediate
from rcagent_brain.stages import StageStore, db_url
from rcagent_core.logging import get_logger
from rcagent_core.schemas import Outcome

log = get_logger(__name__)

HTTP_TIMEOUT_S = 36 * 60.0  # > the brain's remediation timeout (1800 s, ADR-025) plus one stage
POLL_INTERVAL_S = 10.0


class BrainError(RuntimeError):
    """The brain could not produce a result (refused request, unreachable, gave up waiting).

    `partial` = the brain's last persisted run state (`GET /incidents/{id}/status` body, or the
    in-process store's status), when it could be read: the runner records what is there."""

    def __init__(self, message: str, partial: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.partial = partial


class BrainClient(Protocol):
    """One remediation of one incident; returns the brain's result (raises `BrainError`)."""

    name: str

    def remediate(self, req: RemediateRequest) -> RemediateResult: ...


def default_store_path(app_dir: Path) -> Path:
    """`<app>/.dev/runner-brain.db`: the runner's own stage store (owner "inprocess:<pid>")."""
    return app_dir / ".dev" / "runner-brain.db"


class InProcessBrain:
    """The orchestrator in the runner's process. `deps_factory(store)` builds the brain's deps
    (`rcagent_brain.deps.build_deps(store=..., prom=..., jaeger=..., k8s=...)` in the CLI); it is
    called once, on the first remediation, so a configuration (a) matrix never touches the brain."""

    name = "inprocess"

    def __init__(self, store: str | Path, deps_factory: Callable[[StageStore], BrainDeps]) -> None:
        self.store_url = db_url(str(store))
        self._deps_factory = deps_factory
        self._store: StageStore | None = None
        self._deps: BrainDeps | None = None

    def _ready(self) -> tuple[StageStore, BrainDeps]:
        if self._store is None or self._deps is None:
            self._store = StageStore(self.store_url)
            self._deps = self._deps_factory(self._store)
        return self._store, self._deps

    def remediate(self, req: RemediateRequest) -> RemediateResult:
        store, deps = self._ready()
        window = getattr(deps.slo_source, "slo_window", None)
        if req.slo_window is not None and window is not None and window != req.slo_window:
            raise BrainError(f"SLO rate window mismatch: request {req.slo_window}, brain builder {window}")
        try:
            return remediate(req, dataclasses.replace(deps, store=store), store=store)
        except Exception as exc:
            partial = None
            try:
                partial = Orchestrator(dataclasses.replace(deps, store=store)).status(req.run_id)
            except Exception:
                log.exception("brain_status_unreadable", run_id=req.run_id)
            raise BrainError(f"in-process brain failed: {type(exc).__name__}: {exc}", partial) from exc


class HttpBrain:
    """The brain HTTP service. `transport` / `sleep` / `monotonic` are test hooks."""

    name = "http"

    def __init__(
        self,
        base_url: str,
        token: str | None,
        *,
        timeout_s: float = HTTP_TIMEOUT_S,
        poll_interval_s: float = POLL_INTERVAL_S,
        give_up_s: float = 2 * HTTP_TIMEOUT_S,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not token:
            raise BrainError("BRAIN_TOKEN is not set: the brain answers 401")
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(timeout_s, connect=15.0),
            transport=transport,
            trust_env=False,
        )
        self.poll_interval_s = poll_interval_s
        self.give_up_s = give_up_s
        self._sleep = sleep
        self._monotonic = monotonic

    def close(self) -> None:
        self._http.close()

    def remediate(self, req: RemediateRequest) -> RemediateResult:
        try:
            return self._remediate(req)
        except BrainError as exc:
            # Before giving up, read the brain's final status: a finished run is fetched once more
            # (stored result, idempotent); otherwise its partial state goes into the error.
            status = self._status(req.run_id)
            if status is not None and status.get("stage") == "done":
                try:
                    resp = self._http.post(
                        f"/incidents/{req.run_id}/remediate", json=req.model_dump(mode="json")
                    )
                    if resp.status_code == 200:
                        return RemediateResult.model_validate(resp.json())
                except httpx.HTTPError:
                    pass
            raise BrainError(str(exc), status) from exc

    def _status(self, run_id: str) -> dict[str, Any] | None:
        try:
            resp = self._http.get(f"/incidents/{run_id}/status", timeout=15.0)
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        body: dict[str, Any] = resp.json()
        return body

    def _remediate(self, req: RemediateRequest) -> RemediateResult:
        path = f"/incidents/{req.run_id}/remediate"
        body = req.model_dump(mode="json")
        deadline = self._monotonic() + self.give_up_s
        while True:
            try:
                resp = self._http.post(path, json=body)
            except httpx.TransportError as exc:  # dropped connection: the brain keeps driving the run
                log.warning("brain_post_failed", run_id=req.run_id, error=f"{type(exc).__name__}: {exc}")
                self._wait_done(req.run_id, deadline)
                continue
            if resp.status_code == 200:
                return RemediateResult.model_validate(resp.json())
            if resp.status_code in (202, 503):
                log.info("brain_run_in_progress", run_id=req.run_id, status=resp.status_code)
                self._wait_done(req.run_id, deadline)
                continue
            raise BrainError(f"POST {path}: HTTP {resp.status_code}: {resp.text[:300]}")

    def _wait_done(self, run_id: str, deadline: float) -> None:
        """Poll the status until the stage is `done` (or the run is no longer driven)."""
        while True:
            if self._monotonic() >= deadline:
                raise BrainError(f"brain run {run_id} not done within {self.give_up_s:g} s")
            self._sleep(self.poll_interval_s)
            try:
                resp = self._http.get(f"/incidents/{run_id}/status", timeout=15.0)
            except httpx.TransportError as exc:
                log.warning("brain_status_failed", run_id=run_id, error=f"{type(exc).__name__}: {exc}")
                continue
            if resp.status_code == 404:
                return  # never stored: the next POST starts it
            if resp.status_code != 200:
                continue
            status: dict[str, Any] = resp.json()
            if status.get("stage") == "done" or not status.get("running", True):
                return


class FakeBrainClient:
    """Test double: `respond(req)` builds the result (default: one recovered scale_up)."""

    name = "fake"

    def __init__(self, respond: Callable[[RemediateRequest], RemediateResult] | None = None) -> None:
        self.requests: list[RemediateRequest] = []
        self._respond = respond or recovered_result

    def remediate(self, req: RemediateRequest) -> RemediateResult:
        self.requests.append(req)
        return self._respond(req)


def recovered_result(req: RemediateRequest) -> RemediateResult:
    """A minimal recovered result without actions (used when no script is given)."""
    now = datetime.now(UTC)
    return RemediateResult(
        run_id=req.run_id,
        configuration=req.configuration,
        mode=req.mode,
        outcome=Outcome(status="completed", recovered=True, t_recovered=now),
        t_start=now,
        t_end=now,
    )
