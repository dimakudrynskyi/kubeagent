"""Brain HTTP API (FastAPI) around `orchestrator.Orchestrator`.

Endpoints (Bearer `BRAIN_TOKEN` on everything except `GET /health`; with no token configured every
protected endpoint answers 401; the token is compared in constant time):

- `POST /incidents/{run_id}/remediate` body `RemediateRequest` → 200 `RemediateResult`; 409 when the
  run_id exists with a different request or belongs to an in-process runner; 503 when the brain
  shuts down mid-run (the run resumes at the next start). Synchronous
  (up to `remediation_timeout_seconds` + one stage, ~30 min): the remediation runs in a worker
  thread and the request waits for it; if the client disconnects, the worker continues. A call for a
  run whose remediation is already running in this process → 202 `{run_id, stage}` (poll
  `GET .../status`); a call for a finished run → 200 with the stored result (idempotent); a call for an
  unfinished run that is not running (e.g. after a crash) resumes it from its stored stage.
- `GET /incidents/{run_id}/status` → `{run_id, stage, updated_at, running, result}` (partial result).
- `POST /incidents/{run_id}/approve|reject` body `{decided_by, reason, decision_seq, approval_id}`
  (Django, 15 s timeout): fast and idempotent by (run_id, decision_seq): the verdict is stored and the
  waiting worker woken; the incident continues in the worker. Same verdict again → 200; the brain is
  not awaiting this decision → 409 `{detail, awaiting: false}`; conflicting verdict → 409 `{detail}`.
- `GET /budget` → today's API spend and the caps. `GET /health` → DB status, open / running runs.

Startup: every unfinished run owned by the HTTP service (owner "http") is resumed in a worker (see
the orchestrator's resume semantics); shutdown asks running workers to stop at the next stage
boundary (their state stays persisted and is resumed at the next start).

Environment: see `rcagent_brain.deps` (`BRAIN_DB`, `ACTUATOR_URL`, `ACTUATOR_TOKEN`, `DJANGO_URL`,
`BRAIN_TOKEN`, `KUBECONFIG_BRAIN`, `CONFIGS_DIR`, LLM keys).
"""

from __future__ import annotations

import hmac
import os
import threading
from collections.abc import AsyncIterator, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from rcagent_brain.deps import build_deps
from rcagent_brain.models import DecideRequest, RemediateRequest, RemediateResult
from rcagent_brain.orchestrator import Interrupted, Orchestrator, RunConflictError
from rcagent_brain.stages import VerdictKind
from rcagent_core.logging import configure_logging, get_logger

log = get_logger(__name__)

_bearer = HTTPBearer(auto_error=False)
MAX_WORKERS = 8


class Workers:
    """One worker thread per running remediation, keyed by run_id."""

    def __init__(self, max_workers: int = MAX_WORKERS) -> None:
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="brain-incident")
        self._active: dict[str, Future[RemediateResult]] = {}
        self._lock = threading.Lock()

    def submit(self, run_id: str, fn: Callable[[], RemediateResult]) -> tuple[Future[RemediateResult], bool]:
        """(future, started): an already running remediation of `run_id` is returned, not restarted."""
        with self._lock:
            current = self._active.get(run_id)
            if current is not None and not current.done():
                return current, False
            fut = self._pool.submit(fn)
            self._active[run_id] = fut
        fut.add_done_callback(lambda f: self._drop(run_id, f))
        return fut, True

    def _drop(self, run_id: str, fut: Future[RemediateResult]) -> None:
        with self._lock:
            if self._active.get(run_id) is fut:
                del self._active[run_id]
        if fut.cancelled():
            return
        exc = fut.exception()
        if exc is not None:
            log.warning("remediation_worker_ended", run_id=run_id, error=f"{type(exc).__name__}: {exc}")

    def running(self, run_id: str) -> bool:
        with self._lock:
            fut = self._active.get(run_id)
            return fut is not None and not fut.done()

    def count(self) -> int:
        with self._lock:
            return sum(1 for f in self._active.values() if not f.done())

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


def create_app(  # noqa: PLR0915 - the app factory defines its endpoints inline
    orchestrator: Orchestrator, token: str | None, *, resume_on_startup: bool = True
) -> FastAPI:
    workers = Workers()
    store = orchestrator.store
    if not token:
        log.warning("brain_token_missing", detail="every protected endpoint will answer 401")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if resume_on_startup:
            for run_id in orchestrator.open_run_ids():
                log.info("remediation_resume_scheduled", run_id=run_id)
                workers.submit(run_id, lambda rid=run_id: orchestrator.resume(rid))  # type: ignore[misc]
        yield
        orchestrator.stop()
        workers.shutdown()

    app = FastAPI(title="rcagent brain", version="0.1.0", lifespan=lifespan)
    app.state.orchestrator = orchestrator
    app.state.workers = workers

    def require_token(creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> None:
        if not token or creds is None or not hmac.compare_digest(creds.credentials.encode(), token.encode()):
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "invalid or missing bearer token",
                {"WWW-Authenticate": "Bearer"},
            )

    auth = [Depends(require_token)]

    @app.get("/health")
    def health() -> JSONResponse:
        db_ok = store.ping()
        body: dict[str, Any] = {
            "status": "ok" if db_ok else "degraded",
            "db": db_ok,
            "running": workers.count(),
        }
        if db_ok:
            body["open_runs"] = len(store.open_runs())
        return JSONResponse(body, status_code=200 if db_ok else 503)

    @app.post("/incidents/{run_id}/remediate", dependencies=auth)
    def post_remediate(run_id: str, req: RemediateRequest) -> JSONResponse:
        if req.run_id != run_id:
            raise HTTPException(422, "run_id in the path and body differ")
        stored = store.get(run_id)
        if stored is not None and not workers.running(run_id):
            stored_req = RemediateRequest.model_validate_json(stored.request_json)
            if stored_req.model_dump(mode="json") != req.model_dump(mode="json"):
                raise HTTPException(status.HTTP_409_CONFLICT, f"run {run_id} exists with a different request")
            if stored.stage == "done":
                return JSONResponse(orchestrator.remediate(req).model_dump(mode="json"))
        fut, started = workers.submit(run_id, lambda: orchestrator.remediate(req))
        if not started:
            current = store.get(run_id)
            return JSONResponse(
                {"run_id": run_id, "stage": current.stage if current else "slo_before"},
                status_code=status.HTTP_202_ACCEPTED,
            )
        try:
            result = fut.result()
        except RunConflictError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
        except Interrupted:  # shutdown: the run stays persisted and is resumed at the next start
            current = store.get(run_id)
            return JSONResponse(
                {
                    "run_id": run_id,
                    "stage": current.stage if current else None,
                    "detail": "brain shutting down; the remediation resumes at the next start",
                },
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return JSONResponse(result.model_dump(mode="json"))

    @app.get("/incidents/{run_id}/status", dependencies=auth)
    def get_status(run_id: str) -> dict[str, Any]:
        body = orchestrator.status(run_id)
        if body is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"run {run_id} not found")
        body["running"] = workers.running(run_id)
        return body

    def _decide(run_id: str, verdict: VerdictKind, body: DecideRequest) -> JSONResponse:
        result = orchestrator.decide(
            run_id,
            verdict,
            decided_by=body.decided_by,
            decision_seq=body.decision_seq,
            reason=body.reason,
            approval_id=str(body.approval_id) if body.approval_id is not None else None,
        )
        return JSONResponse(result.body, status_code=result.status_code)

    @app.post("/incidents/{run_id}/approve", dependencies=auth)
    def post_approve(run_id: str, body: DecideRequest) -> JSONResponse:
        return _decide(run_id, "approved", body)

    @app.post("/incidents/{run_id}/reject", dependencies=auth)
    def post_reject(run_id: str, body: DecideRequest) -> JSONResponse:
        return _decide(run_id, "rejected", body)

    @app.get("/budget", dependencies=auth)
    def get_budget() -> dict[str, Any]:
        budget = orchestrator.deps.budget
        if budget is None:
            return {"enabled": False, "date": f"{datetime.now(UTC):%Y-%m-%d}"}
        return {
            "enabled": True,
            "date": f"{datetime.now(UTC):%Y-%m-%d}",
            "spent_today_usd": budget.spent_today(),
            "spent_total_usd": budget.spent_total(),
            "caps": budget.caps.model_dump(mode="json"),
        }

    return app


def app_from_env() -> FastAPI:
    """The service as configured by the environment (see `rcagent_brain.deps`)."""
    configure_logging()
    return create_app(Orchestrator(build_deps()), token=os.environ.get("BRAIN_TOKEN") or None)


_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    """Module-level `app` for `uvicorn rcagent_brain.app:app`, built from the environment on first
    access, so importing this module (tests, `create_app`) opens no database."""
    global _app  # noqa: PLW0603
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if _app is None:
        _app = app_from_env()
    return _app
