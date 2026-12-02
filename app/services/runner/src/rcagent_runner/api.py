"""Runner HTTP facade for the control plane / UI (FastAPI, `uvicorn rcagent_runner.api:app`, port 8013).

Every endpoint needs `Authorization: Bearer <RUNNER_TOKEN>` (constant-time comparison; with no token
configured every endpoint answers 401). One incident at a time:

- `POST /runs` `{scenario_id, configuration, llm|null, mode}` → 202 `{run_id, ..., stage: "queued"}`;
  the incident (`incident.run_incident`) runs in a background thread. Validation as in the control
  plane: (a), (g): llm null and mode auto; (v): mode dry-run; (b), (full): llm required (a known,
  non-placeholder configuration of configs/llms.yaml) → 422. 409 when a run is active in this process,
  an active fault is on record (`results/raw/.active/`) or another runner (e.g. a remote matrix)
  holds the cluster run lease (`lease.py`); 503 when the lease cannot be read. Mode human-approve runs
  through the brain HTTP service (`BRAIN_URL`, `BRAIN_TOKEN`); all others through the in-process orchestrator.
- `GET /runs/{run_id}` → `{run_id, stage, status, lines, record_path, ...}` (`?lines=N` last progress
  lines); runs of earlier processes are found by their record on disk.
- `POST /cleanup` → undo the faults on record and delete every rcagent chaos object (409 while a run
  is active here or another runner holds a valid run lease — it would remove that runner's fault;
  503 when the lease cannot be read). There is no force over HTTP: use `runner cleanup --force`.
- `GET /status` → active run, faults on record, chaos objects (cluster errors are reported, not
  raised).

Progress: every stage change is posted best effort (2 s timeout, never fails the run) to
`POST {DJANGO_URL}/api/control/events` `{run_id, stage, detail, t}` with Bearer `RUNNER_TOKEN`.
Stages (fixed): queued, baseline, injected, detecting, detected, ranked, remediating, cleanup,
record_written (detail {path}), failed.

Environment: `RUNNER_TOKEN`, `DJANGO_URL` (unset = no events), `RUNNER_EXPERIMENT` (experiment id of
UI runs, default `ui`), plus everything the CLI reads (`rcagent_runner.cli`).
"""

from __future__ import annotations

import hmac
import os
import re
import threading
import traceback
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Protocol

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict

from rcagent_core.logging import configure_logging, get_logger
from rcagent_core.schemas import IncidentRecord
from rcagent_runner.runspec import new_run_id, validate_run

log = get_logger(__name__)

STAGES: tuple[str, ...] = (
    "queued",
    "baseline",
    "injected",
    "detecting",
    "detected",
    "ranked",
    "remediating",
    "cleanup",
    "record_written",
    "failed",
)
EVENT_TIMEOUT_S = 2.0
RUN_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,200}")
MAX_LINES = 200

_bearer = HTTPBearer(auto_error=False)

Progress = Callable[[str, dict[str, Any]], None]


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario_id: str
    configuration: str
    llm: str | None = None
    mode: str = "auto"


class Executor(Protocol):
    """What the facade needs from the stand (`StandExecutor`; fakes in tests)."""

    experiment_id: str

    def scenario_ids(self) -> list[str]: ...

    def preflight(self, body: RunBody) -> dict[str, str]:
        """Errors that validation of the body alone cannot see (placeholder LLM, missing token)."""
        ...

    def active_faults(self) -> list[str]: ...

    def execute(self, body: RunBody, run_id: str, progress: Progress) -> IncidentRecord: ...

    def cleanup(self) -> dict[str, Any]: ...

    def stand_status(self) -> dict[str, Any]: ...

    def find_record(self, run_id: str) -> Path | None: ...

    def known_llms(self) -> list[str]: ...

    def interrupt(self, run_id: str) -> None:
        """Persist what an interrupted run leaves behind (its fault entry stays on record)."""
        ...

    def foreign_lease(self) -> str | None:
        """Holder id of another runner's valid run lease, None when free or ours; raises when the
        lease cannot be read."""
        ...


class EventSink:
    """Best-effort `POST {DJANGO_URL}/api/control/events`; disabled without a URL."""

    def __init__(
        self, base_url: str | None, token: str | None, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._http = (
            httpx.Client(
                base_url=base_url.rstrip("/"),
                headers={"Authorization": f"Bearer {token}"} if token else {},
                timeout=EVENT_TIMEOUT_S,
                transport=transport,
                trust_env=False,
            )
            if base_url
            else None
        )

    def send(self, run_id: str, stage: str, detail: dict[str, Any], t: datetime) -> None:
        if self._http is None:
            return
        body = {"run_id": run_id, "stage": stage, "detail": detail, "t": t.isoformat()}
        try:
            resp = self._http.post("/api/control/events", json=body)
            if resp.status_code >= 300:
                log.info("runner_event_refused", run_id=run_id, stage=stage, status=resp.status_code)
        except Exception as exc:  # never fails the run
            log.info("runner_event_failed", run_id=run_id, stage=stage, error=type(exc).__name__)


@dataclass
class RunInfo:
    run_id: str
    body: RunBody
    experiment_id: str
    t_queued: datetime
    stage: str = "queued"
    status: str | None = None  # outcome status once the record is written
    record_path: str | None = None
    error: str | None = None
    done: bool = False
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_LINES))

    def view(self, n: int) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "experiment_id": self.experiment_id,
            **self.body.model_dump(),
            "stage": self.stage,
            "status": self.status,
            "done": self.done,
            "record_path": self.record_path,
            "error": self.error,
            "t_queued": self.t_queued.isoformat(),
            "lines": list(self.lines)[-n:] if n > 0 else [],
        }


def _json_safe(detail: dict[str, Any]) -> dict[str, Any]:
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in detail.items()}


class RunnerService:
    """One incident at a time; runs in a daemon thread, tracked in memory."""

    def __init__(
        self,
        executor: Executor,
        events: EventSink | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.executor = executor
        self.events = events or EventSink(None, None)
        self.clock = clock
        self.runs: dict[str, RunInfo] = {}
        self.active: str | None = None
        self.threads: dict[str, threading.Thread] = {}
        self._busy = threading.Lock()  # held for the whole run (and for a cleanup)
        self._lock = threading.Lock()  # guards `runs` / `active`

    def _progress(self, info: RunInfo) -> Progress:
        def emit(stage: str, detail: dict[str, Any]) -> None:
            now = self.clock()
            detail = _json_safe(detail)
            with self._lock:
                if stage != "failed" or not info.done:
                    info.stage = stage
                if stage == "record_written":
                    info.record_path = str(detail.get("path")) if detail.get("path") else None
                    info.status = detail.get("status")
                info.lines.append(
                    f"{now.isoformat()} {stage} {detail}" if detail else f"{now.isoformat()} {stage}"
                )
            self.events.send(info.run_id, stage, detail, now)

        return emit

    def _lease_conflict(self) -> tuple[int, dict[str, Any]] | None:
        try:
            holder = self.executor.foreign_lease()
        except Exception as exc:
            return status.HTTP_503_SERVICE_UNAVAILABLE, {"detail": f"run lease unreadable: {exc}"}
        if holder is not None:
            return status.HTTP_409_CONFLICT, {
                "detail": "another runner holds the cluster run lease (e.g. a remote matrix)",
                "lease_holder": holder,
            }
        return None

    def start(self, body: RunBody) -> tuple[int, dict[str, Any]]:
        errors = self.validate(body)
        if errors:
            return 422, {"detail": errors}
        if not self._busy.acquire(blocking=False):
            return status.HTTP_409_CONFLICT, {"detail": "a run is active", "run_id": self.active}
        started = False
        try:
            conflict = self._lease_conflict()
            if conflict is not None:
                return conflict
            try:
                active = self.executor.active_faults()
            except Exception as exc:
                return status.HTTP_503_SERVICE_UNAVAILABLE, {"detail": f"active-fault registry: {exc}"}
            if active:
                return status.HTTP_409_CONFLICT, {
                    "detail": "active faults or leftover actions on record; POST /cleanup first",
                    "active_faults": active,
                }
            conf = body.configuration
            llm = None if conf in ("a", "g") else body.llm
            run_id = self._unique_id(new_run_id(self.clock(), body.scenario_id, conf, llm, 1))  # type: ignore[arg-type]
            info = RunInfo(
                run_id=run_id, body=body, experiment_id=self.executor.experiment_id, t_queued=self.clock()
            )
            with self._lock:
                self.runs[run_id] = info
                self.active = run_id
            progress = self._progress(info)
            progress(
                "queued",
                {"scenario_id": body.scenario_id, "configuration": conf, "llm": llm, "mode": body.mode},
            )
            thread = threading.Thread(
                target=self._work, args=(info, progress), name=f"run-{run_id}", daemon=True
            )
            self.threads[run_id] = thread
            thread.start()
            started = True
            return status.HTTP_202_ACCEPTED, info.view(0) | {"stage": "queued"}
        finally:
            if not started:  # any failure before the worker owns the lock releases it
                with self._lock:
                    self.active = None
                self._busy.release()

    def _unique_id(self, run_id: str) -> str:
        """Never reuse a run id (two starts within one second): suffix -2, -3, ..."""
        candidate, n = run_id, 1
        while candidate in self.runs or self.executor.find_record(candidate) is not None:
            n += 1
            candidate = f"{run_id}-{n}"
        return candidate

    def shutdown(self) -> None:
        """SIGTERM / shutdown: mark the active run interrupted and let the executor persist what must
        be undone (the fault stays on record, so the next preflight refuses until `POST /cleanup`)."""
        with self._lock:
            info = self.runs.get(self.active) if self.active else None
        if info is None:
            return
        try:
            self.executor.interrupt(info.run_id)
        except Exception:
            log.exception("runner_api_interrupt_failed", run_id=info.run_id)
        reason = "interrupted: runner API shut down during the run; POST /cleanup before the next run"
        with self._lock:
            info.error = reason
            info.stage = "failed"
            info.done = True
        self.events.send(info.run_id, "failed", {"reason": reason}, self.clock())

    def _work(self, info: RunInfo, progress: Progress) -> None:
        try:
            record = self.executor.execute(info.body, info.run_id, progress)
            with self._lock:
                info.status = record.outcome.status
        except Exception as exc:
            log.exception("runner_api_run_failed", run_id=info.run_id)
            with self._lock:
                info.error = f"{type(exc).__name__}: {exc}"
                info.lines.extend(traceback.format_exc().rstrip().splitlines()[-20:])
            progress("failed", {"reason": info.error})
        finally:
            with self._lock:
                info.done = True
                if info.stage != "record_written":
                    info.stage = "failed"
                self.active = None
            self._busy.release()

    def validate(self, body: RunBody) -> dict[str, str]:
        if body.scenario_id not in self.executor.scenario_ids():
            return {"scenario_id": f"unknown scenario {body.scenario_id!r}"}
        errors = validate_run(body.configuration, body.llm, body.mode, self.executor.known_llms())
        return errors or self.executor.preflight(body)

    def get(self, run_id: str, lines: int) -> dict[str, Any] | None:
        if not RUN_ID_RE.fullmatch(run_id):
            return None
        with self._lock:
            info = self.runs.get(run_id)
            if info is not None:
                return info.view(lines)
        path = self.executor.find_record(run_id)
        if path is None:
            return None
        try:
            outcome = IncidentRecord.model_validate_json(path.read_text()).outcome.status
        except Exception:
            outcome = None
        return {
            "run_id": run_id,
            "stage": "record_written",
            "status": outcome,
            "done": True,
            "record_path": str(path),
        }

    def cleanup(self) -> tuple[int, dict[str, Any]]:
        if not self._busy.acquire(blocking=False):
            return status.HTTP_409_CONFLICT, {"detail": "a run is active", "run_id": self.active}
        try:
            conflict = self._lease_conflict()
            if conflict is not None:
                return conflict
            return status.HTTP_200_OK, self.executor.cleanup()
        except Exception as exc:
            log.exception("runner_api_cleanup_failed")
            return status.HTTP_502_BAD_GATEWAY, {"detail": f"{type(exc).__name__}: {exc}"}
        finally:
            self._busy.release()

    def status(self) -> dict[str, Any]:
        with self._lock:
            active = self.runs.get(self.active) if self.active else None
            body: dict[str, Any] = {
                "active_run": active.run_id if active else None,
                "active_stage": active.stage if active else None,
            }
        try:
            body["active_faults"] = self.executor.active_faults()
        except Exception as exc:
            body["active_faults_error"] = f"{type(exc).__name__}: {exc}"
        try:
            body.update(self.executor.stand_status())
        except Exception as exc:
            body["stand_error"] = f"{type(exc).__name__}: {exc}"
        return body


def create_app(service: RunnerService, token: str | None) -> FastAPI:
    if not token:
        log.warning("runner_token_missing", detail="every endpoint will answer 401")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        service.shutdown()  # uvicorn runs this on SIGTERM / SIGINT

    app = FastAPI(title="rcagent runner", version="0.1.0", lifespan=lifespan)
    app.state.service = service

    def require_token(creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> None:
        if not token or creds is None or not hmac.compare_digest(creds.credentials.encode(), token.encode()):
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "invalid or missing bearer token",
                {"WWW-Authenticate": "Bearer"},
            )

    auth = [Depends(require_token)]

    @app.post("/runs", dependencies=auth)
    def post_run(body: RunBody) -> JSONResponse:
        code, payload = service.start(body)
        return JSONResponse(payload, status_code=code)

    @app.get("/runs/{run_id}", dependencies=auth)
    def get_run(run_id: str, lines: Annotated[int, Query(ge=0, le=MAX_LINES)] = 20) -> dict[str, Any]:
        view = service.get(run_id, lines)
        if view is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"run {run_id} not found")
        return view

    @app.post("/cleanup", dependencies=auth)
    def post_cleanup() -> JSONResponse:
        code, payload = service.cleanup()
        return JSONResponse(payload, status_code=code)

    @app.get("/status", dependencies=auth)
    def get_status() -> dict[str, Any]:
        return service.status()

    return app


class StandExecutor:
    """The real stand: clients are built on first use, so the app starts without the cluster."""

    def __init__(self, experiment_id: str = "ui") -> None:
        from rcagent_core.llm.base import default_llms_path, load_llms  # noqa: PLC0415
        from rcagent_core.settings import Settings  # noqa: PLC0415
        from rcagent_runner.scenarios import load_scenarios  # noqa: PLC0415
        from rcagent_runner.state import ActiveFaultStore  # noqa: PLC0415

        self.experiment_id = experiment_id
        self.settings = Settings()
        self._scenarios = load_scenarios(self.settings.configs_dir / "scenarios.yaml")
        self._llms = load_llms(default_llms_path(self.settings.configs_dir))
        self._active = ActiveFaultStore(self.settings.results_dir)
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {}

    def _stand(self) -> dict[str, Any]:
        from rcagent_runner import cli  # noqa: PLC0415  (typer + kubernetes only when a run starts)
        from rcagent_runner.incident import BaselineCache  # noqa: PLC0415

        with self._lock:
            if not self._state:
                rt = cli.runtime()
                self._state = {
                    "rt": rt,
                    "deps": cli.incident_deps(rt),
                    "cache": BaselineCache(),
                    "brains": {},
                }
            return self._state

    def scenario_ids(self) -> list[str]:
        return [s.id for s in self._scenarios]

    def known_llms(self) -> list[str]:
        return sorted(self._llms.providers)

    def preflight(self, body: RunBody) -> dict[str, str]:
        if body.llm is not None and body.llm in self._llms.providers:
            if self._llms.providers[body.llm].model == "PLACEHOLDER":
                return {"llm": f"{body.llm} is a placeholder in configs/llms.yaml (ADR-002)"}
        if body.mode == "human-approve" and not os.environ.get("BRAIN_TOKEN"):
            return {"mode": "human-approve needs the brain service: BRAIN_TOKEN is not set"}
        return {}

    def active_faults(self) -> list[str]:
        return [a.run_id for a in self._active.all()]

    def execute(self, body: RunBody, run_id: str, progress: Progress) -> IncidentRecord:
        from rcagent_runner import cli  # noqa: PLC0415
        from rcagent_runner.faults import build_fault  # noqa: PLC0415
        from rcagent_runner.incident import run_incident  # noqa: PLC0415
        from rcagent_runner.scenarios import by_id  # noqa: PLC0415

        st = self._stand()
        rt = st["rt"]
        sc = by_id(rt.scenarios, body.scenario_id)
        brain = None
        if body.configuration != "a":
            kind = "http" if body.mode == "human-approve" else "inprocess"
            if kind not in st["brains"]:
                st["brains"][kind] = cli.make_brain(rt, kind)
            brain = st["brains"][kind]
        try:
            return run_incident(
                sc,
                build_fault(sc, rt.fault_ctx),
                st["deps"],
                experiment_id=self.experiment_id,
                configuration=body.configuration,  # type: ignore[arg-type]
                seed=42,
                seq=1,
                llm=body.llm,
                mode=body.mode,
                brain=brain,
                baseline_cache=st["cache"],
                run_id=run_id,
                progress=progress,
            )
        finally:
            lease = st["deps"].lease
            if lease is not None:
                lease.release()  # taken by run_incident before the preflight

    def interrupt(self, run_id: str) -> None:
        from rcagent_core.schemas import GroundTruth  # noqa: PLC0415
        from rcagent_runner.actuator import RunnerActuator, undo_candidates  # noqa: PLC0415

        for state in self._active.all():
            if state.run_id != run_id:
                continue
            gt = GroundTruth(
                fault_type=state.scenario.fault_type, target=state.scenario.target, t_inject=state.t_inject
            )
            try:
                ids = [a.action_id for a in undo_candidates(RunnerActuator().list_actions(run_id), gt)]
            except Exception as exc:
                ids = []
                state.extra["actuator_list_error"] = f"{type(exc).__name__}: {exc}"
            state.leftover_actions = sorted(set(state.leftover_actions) | set(ids))
            state.extra["interrupted"] = datetime.now(UTC).isoformat()
            self._active.save(state)

    def foreign_lease(self) -> str | None:
        lease = self._stand()["deps"].lease
        if lease is None:
            return None
        held = lease.foreign()
        return held.holder_id if held is not None else None

    def cleanup(self) -> dict[str, Any]:
        from rcagent_runner import cli  # noqa: PLC0415

        st = self._stand()
        rt = st["rt"]
        lease = st["deps"].lease
        remaining = {state.run_id: cli.undo_fault(rt, state) for state in rt.active.all()}
        deleted = rt.chaos.cleanup_all(keep_run_labels=lease.protected_run_labels() if lease else ())
        return {
            "undone": sorted(remaining),
            "not_undone": {k: v for k, v in remaining.items() if v},
            "chaos_deleted": deleted,
            "active_chaos": rt.chaos.list_active(),
            "integrity": cli.stand_integrity(rt),
        }

    def stand_status(self) -> dict[str, Any]:
        from rcagent_runner import cli  # noqa: PLC0415

        rt = self._stand()["rt"]
        return {"chaos_objects": rt.chaos.list_active(), "integrity": cli.stand_integrity(rt)}

    def find_record(self, run_id: str) -> Path | None:
        raw = self.settings.results_dir / "raw"
        if not RUN_ID_RE.fullmatch(run_id) or not raw.exists():
            return None
        return next(iter(sorted(raw.glob(f"*/{run_id}.json"))), None)


def app_from_env() -> FastAPI:
    configure_logging()
    token = os.environ.get("RUNNER_TOKEN") or None
    service = RunnerService(
        StandExecutor(os.environ.get("RUNNER_EXPERIMENT") or "ui"),
        EventSink(os.environ.get("DJANGO_URL") or None, token),
    )
    return create_app(service, token)


_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    """Module-level `app` for `uvicorn rcagent_runner.api:app`, built from the environment on first
    access, so importing this module (tests, `create_app`) touches no cluster and no config."""
    global _app  # noqa: PLW0603
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if _app is None:
        _app = app_from_env()
    return _app
