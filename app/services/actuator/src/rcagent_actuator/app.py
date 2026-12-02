"""Actuator HTTP API (FastAPI). The only process holding write credentials to the stand.

Flow of `POST /actions` (each arrow is a persisted, audited compare-and-set transition):

    requested ─┬─ kill switch on ────────────────────────────▶ refused "kill_switch: …"
               ├─ target not in ACTIONABLE ─────────────────▶ refused "target: …"
               ├─ live request, N_max executed already ─────▶ refused "n_max: …"
               ├─ "before" not recordable ──────────────────▶ refused "before_unavailable: …"
               └─ before_recorded ─┬─ invalid (validate) ───▶ failed  (undo = None)
                                   ├─ dry-run ──────────────▶ done    (dry_run=True)
                                   ├─ kill switch flipped ──▶ failed  "kill_switch: …"
                                   └─ executing ─ writes ─┬─▶ done
                                                          └─▶ failed

- Synchronous: `POST /actions` blocks until the action reaches a terminal state (restart_pod waits
  up to 120 s per pod, rollback up to 300 s). Clients must use a timeout of at least 10 minutes,
  or, after a timeout / dropped connection, poll `GET /actions/{id}` (or re-POST the same key, which
  returns the stored record) until the state is terminal (done, failed, refused, rolled_back).
- Idempotency: `(incident_id, seq)` is unique; a repeated request returns the stored record (200) and
  never executes again, even if the body differs (a warning is logged). A `refused` key is burned:
  to try again after the kill switch is off, send a NEW seq.
- Refusal / stop causes are machine-distinguishable by error prefix: `kill_switch:`, `target:`,
  `n_max:` and `before_unavailable:` (`rcagent_actuator.ERR_KILL_SWITCH`, `ERR_TARGET`, `ERR_N_MAX`,
  `ERR_BEFORE_UNAVAILABLE`). All four end in `refused` from `requested` with no cluster call.
- Target allowlist: a target outside `rcagent_core.catalog.ACTIONABLE` (the application's own
  workloads; not loadgenerator, not frontend-proxy, not another namespace) is refused (`target:`).
- Per-incident action limit (P4 enforced again here, defence in depth against a faulty brain): a new
  live request (mode not dry-run and `ACTUATOR_DRY_RUN_ONLY` off) is refused (`n_max:`) when the
  incident already has `PolicyConfig.n_max` live actions in `EXECUTED_STATES` (done, failed,
  rolled_back; dry-run rows and refused rows are not counted). Dry-run requests are neither counted
  nor refused by this rule. Actions of one incident are serialised by a per-incident lock (taken
  before the per-target lock), so concurrent requests cannot both pass the count. A replay of an
  existing `(incident_id, seq)` returns the stored record and is never re-checked.
- `validate` runs after "before" is recorded and before the dry-run branch, so an invalid action
  (traffic_limit on a non-frontend target, scale_up at max_replicas, no previous revision) is `failed`
  with no undo in both modes, and a later rollback cannot write anything.
- `executing` is persisted BEFORE the first cluster write; recovery at startup reconciles such rows.
- Actions on one target are serialised by a per-target lock (two actions on one Deployment cannot
  interleave). The kill switch is checked after the lock is taken (a queued action sees a switch
  flipped while it waited), again right before `executing`, and between pods of restart_pod.
- Kill switch: when enabled, new actions are refused; rollbacks (`POST /actions/{id}/rollback`) are
  still allowed, because undo moves the stand back to its recorded "before" state (the safe direction).
  A rollback whose cluster state already equals "before" makes no write (`after.note`).
- Rollback idempotency and retry: a repeated `POST /actions/{id}/rollback` returns the stored
  RollbackRecord and runs nothing. `?retry=true` re-runs the (idempotent) undo only when the stored
  record has `restored=False` (a failed undo, incl. one closed by crash recovery): the transition
  `rolled_back -> rolled_back` stores the new attempt as the row's rollback, the audit gets
  `rollback_retry_started` (with the attempt number) and the new transition event (with the new
  RollbackRecord); earlier attempts stay in the append-only audit. With `restored=True` stored,
  `retry=true` returns the stored record unchanged. A crash during a retry leaves the previous
  (failed) attempt stored; recovery does not resume retries — retry again.
- Rollout wait timeout during an undo: `restored` is re-judged against the cluster (recovery.py);
  spec back at "before" → `restored=True`, `error` "undo rollout wait timed out (spec restored): …".
- Startup recovery (lifespan): if some open rows / interrupted rollbacks cannot be reconciled (e.g.
  the cluster is unreachable), their ids are kept and every NEW `POST /actions` first retries
  recovery of exactly those rows (under their target locks); while any of them remains, it answers
  503 with detail "recovery_pending: …" and inserts nothing. A replay of an existing key still
  returns the stored record. Rollbacks stay allowed. `/health` reports `recovery_pending` (count).
- Auth, two scopes (least privilege for the control plane):
  - `ACTUATOR_TOKEN` (full: brain, operator scripts) — every endpoint, incl. `POST /actions` and
    `POST /actions/{id}/rollback`, the only ones that write to the cluster;
  - `ACTUATOR_READ_TOKEN` (read: Django/UI) — `GET /actions`, `GET /actions/{id}`, `GET
    /kill-switch` and `POST /kill-switch` with `enabled: true` only (it may stop the loop, never
    resume it: disabling the kill switch needs the full token, else 403); on a write endpoint it
    gets 403. Unset = the read endpoints accept only the full token. `GET /health` is open and
    always reports `version` (package rcagent-actuator) and `policy_digest` (`PolicyConfig.digest()`
    of the loaded policy.yaml; the runner compares it with its own), also when the db is down.
    Unknown/missing token → 401; no full token configured → every protected endpoint answers 401.
    Both comparisons are constant-time (`hmac.compare_digest`) and always both evaluated.
- `ACTUATOR_DRY_RUN_ONLY=1`: every action is recorded as dry-run whatever its mode (guard for
  end-to-end runs without cluster writes). Mode `human-approve` is resolved upstream (brain); once
  the actuator is called, it executes like `auto`.

Environment of the module-level `app`: `ACTUATOR_DB` (default `sqlite:///./actuator.db`; compose:
`postgresql+psycopg://…` on the control-plane postgres), `ACTUATOR_DB_SCHEMA` (PostgreSQL schema,
default `actuator`),
`KUBECONFIG_ACTUATOR` (default `infra/kubeconfigs/actuator-rw.kubeconfig`; loaded lazily on the first
cluster call, so `/health` works without it), `ACTUATOR_TOKEN`, `ACTUATOR_READ_TOKEN`, `KILL_SWITCH`,
`ACTUATOR_DRY_RUN_ONLY`,
`BOUTIQUE_NAMESPACE`, `CONFIGS_DIR` (policy.yaml). One actuator process per database (see recovery).
"""

from __future__ import annotations

import hmac
import importlib.metadata
import os
import threading
from collections.abc import AsyncIterator, Collection, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict

from rcagent_actuator import ERR_BEFORE_UNAVAILABLE, ERR_KILL_SWITCH, ERR_N_MAX, ERR_TARGET
from rcagent_actuator.actions import Action, ActionError, ActionInterruptedError, build_actions
from rcagent_actuator.k8s import K8sWriter, Writer
from rcagent_actuator.recovery import recover, run_undo, unrecovered
from rcagent_actuator.state import (
    DEFAULT_LIST_LIMIT,
    ActionStore,
    DuplicateKeyError,
    KillSwitchState,
    StateConflictError,
    utcnow,
)
from rcagent_core.catalog import ACTIONABLE
from rcagent_core.logging import configure_logging, get_logger
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import ActionName, ActionRecord, ActionRequest, RollbackRecord

log = get_logger(__name__)

DEFAULT_DB = "sqlite:///./actuator.db"
DEFAULT_KUBECONFIG = "infra/kubeconfigs/actuator-rw.kubeconfig"
APP_VERSION = "0.1.0"  # FastAPI app version; `/health` falls back to it if the package is not installed
_TRUTHY = frozenset({"1", "true", "yes", "on"})
ERR_RECOVERY_PENDING = "recovery_pending:"  # detail of the 503 on POST /actions
# Module level: endpoint annotations are strings (PEP 563) that FastAPI resolves in module globals.
_bearer = HTTPBearer(auto_error=False)


def package_version() -> str:
    """Installed version of the rcagent-actuator distribution, else `APP_VERSION`."""
    try:
        return importlib.metadata.version("rcagent-actuator")
    except importlib.metadata.PackageNotFoundError:
        return APP_VERSION


def _token_matches(presented: bytes, expected: str | None) -> bool:
    """Constant-time comparison; an unset/empty expected token never matches."""
    if not expected:
        hmac.compare_digest(presented, presented)  # same work either way
        return False
    return hmac.compare_digest(presented, expected.encode())


class KillSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    reason: str = ""
    changed_by: str = "api"


class TargetLocks:
    """One re-entrant lock per target name."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.RLock] = {}

    @contextmanager
    def hold(self, target: str) -> Iterator[None]:
        with self._guard:
            lock = self._locks.setdefault(target, threading.RLock())
        with lock:
            yield


class LazyK8sWriter:
    """`Writer` that builds the real `K8sWriter` on first use (the app starts without a kubeconfig)."""

    def __init__(self, kubeconfig: Path | str, namespace: str = "boutique") -> None:
        self.kubeconfig = kubeconfig
        self.namespace = namespace
        self._writer: K8sWriter | None = None
        self._lock = threading.Lock()

    def _w(self) -> K8sWriter:
        with self._lock:
            if self._writer is None:
                self._writer = K8sWriter(self.kubeconfig, self.namespace)
            return self._writer

    def deployment_state(self, name: str) -> dict[str, Any]:
        return self._w().deployment_state(name)

    def delete_pod(self, name: str) -> None:
        self._w().delete_pod(name)

    def wait_ready(self, deployment: str, timeout_s: int = 300, gone: Collection[str] = ()) -> None:
        self._w().wait_ready(deployment, timeout_s, gone)

    def wait_pods_ready(
        self, deployment: str, count: int, timeout_s: int = 300, exclude: Collection[str] = ()
    ) -> list[str]:
        return self._w().wait_pods_ready(deployment, count, timeout_s, exclude)

    def scale(self, deployment: str, replicas: int) -> None:
        self._w().scale(deployment, replicas)

    def patch_template_from_replicaset(self, deployment: str, rs_name: str) -> None:
        self._w().patch_template_from_replicaset(deployment, rs_name)

    def rollout_restart(self, deployment: str) -> None:
        self._w().rollout_restart(deployment)

    def get_configmap_value(self, name: str, key: str) -> str | None:
        return self._w().get_configmap_value(name, key)

    def patch_configmap(self, name: str, data: dict[str, str]) -> None:
        self._w().patch_configmap(name, data)


class RecoveryPendingError(RuntimeError):
    """Rows left open by a failed startup recovery are still not reconciled (HTTP 503)."""


def _request_differs(stored: ActionRequest | None, req: ActionRequest) -> bool:
    return stored is not None and stored.model_dump(mode="json") != req.model_dump(mode="json")


class Actuator:
    """The action flow, independent of HTTP (the endpoints are thin wrappers)."""

    def __init__(
        self,
        store: ActionStore,
        actions: Mapping[ActionName, Action],
        dry_run_only: bool = False,
        n_max: int | None = None,
    ) -> None:
        """`n_max`: live actions per incident (`PolicyConfig.n_max`); None = no limit."""
        self.store = store
        self.actions = actions
        self.dry_run_only = dry_run_only
        self.n_max = n_max
        self.locks = TargetLocks()
        self.incident_locks = TargetLocks()  # same mechanism, keyed by incident_id
        self.pending_recovery: frozenset[str] = frozenset()  # ids a startup recovery left open
        self._recovery_lock = threading.Lock()

    def recover(self, only: Collection[str] | None = None) -> None:
        """Run crash recovery (all rows at startup, `only` these ids on a lazy retry) and keep the ids
        that are still not reconciled."""
        recover(self.store, self.actions, only=only, hold=self.locks.hold)
        left = unrecovered(self.store)
        self.pending_recovery = frozenset(left if only is None else left.intersection(only))
        if self.pending_recovery:
            log.error("recovery_incomplete", pending=sorted(self.pending_recovery))

    def ensure_recovered(self) -> None:
        """Retry recovery of the rows a startup recovery left open; `RecoveryPendingError` if any
        is still open."""
        if not self.pending_recovery:
            return
        with self._recovery_lock:
            if self.pending_recovery:
                self.recover(only=self.pending_recovery)
            pending = sorted(self.pending_recovery)
        if pending:
            raise RecoveryPendingError(
                f"{ERR_RECOVERY_PENDING} startup recovery could not reconcile {len(pending)} action(s) "
                f"with the cluster ({', '.join(pending)}); retried on every POST /actions"
            )

    def submit(self, req: ActionRequest) -> tuple[ActionRecord, bool]:
        """Returns (record, created). An existing `(incident_id, seq)` is returned unchanged."""
        existing = self.store.get_by_key(req.incident_id, req.seq)
        if existing is None:
            self.ensure_recovered()
            try:
                return self._run(self.store.insert(req), req), True
            except DuplicateKeyError:  # a concurrent request with the same key inserted first
                existing = self.store.get_by_key(req.incident_id, req.seq)
                if existing is None:
                    raise
        if _request_differs(self.store.get_request(existing.action_id), req):
            log.warning(
                "action_replay_differs",
                action_id=existing.action_id,
                incident_id=req.incident_id,
                seq=req.seq,
                request=req.model_dump(mode="json"),
            )
        return existing, False

    def _stop_reason(self) -> str | None:
        ks = self.store.kill_switch()
        return (ks.reason or "enabled") if ks.enabled else None

    def _refusal(self, rec: ActionRecord, dry_run: bool) -> str | None:
        """Error of a refusal checked before "before" is recorded (no cluster call), or None."""
        reason = self._stop_reason()
        if reason is not None:
            return f"{ERR_KILL_SWITCH} {reason}"
        if rec.target not in ACTIONABLE:
            return f"{ERR_TARGET} {rec.target!r} is not an actionable service ({', '.join(ACTIONABLE)})"
        if self.n_max is not None and not dry_run:
            done = self.store.count_executed(rec.incident_id)
            if done >= self.n_max:
                return (
                    f"{ERR_N_MAX} incident {rec.incident_id} already has {done} executed action(s), "
                    f"N_max = {self.n_max}"
                )
        return None

    def _run(self, rec: ActionRecord, req: ActionRequest) -> ActionRecord:  # noqa: PLR0911 (one exit per edge)
        aid, target, params = rec.action_id, rec.target, rec.params
        action = self.actions[rec.action]
        dry_run = req.mode == "dry-run" or self.dry_run_only
        # Lock order: incident, then target (rollback takes only the target lock: no cycle).
        with self.incident_locks.hold(rec.incident_id), self.locks.hold(target):
            refusal = self._refusal(rec, dry_run)
            if refusal is not None:
                return self.store.transition(aid, "requested", "refused", error=refusal, t_done=utcnow())
            try:
                before = action.record_before(target, params)
                undo = action.undo_spec(before)
            except Exception as exc:  # no action starts without a recorded "before" state
                return self.store.transition(
                    aid, "requested", "refused", error=f"{ERR_BEFORE_UNAVAILABLE} {exc}", t_done=utcnow()
                )
            self.store.transition(
                aid, "requested", "before_recorded", before=before, undo=undo, t_before_recorded=utcnow()
            )
            try:
                action.validate(target, params, before)
            except ActionError as exc:  # nothing was written, so there is nothing to undo
                return self.store.transition(
                    aid, "before_recorded", "failed", error=str(exc), undo=None, t_done=utcnow()
                )
            if dry_run:
                return self.store.transition(aid, "before_recorded", "done", dry_run=True, t_done=utcnow())
            reason = self._stop_reason()
            if reason is not None:
                return self.store.transition(
                    aid,
                    "before_recorded",
                    "failed",
                    error=f"{ERR_KILL_SWITCH} {reason}",
                    undo=None,
                    t_done=utcnow(),
                )
            self.store.transition(aid, "before_recorded", "executing")
            try:
                after = action.execute(target, params, before, stop=self._stop_reason)
            except ActionInterruptedError as exc:
                log.warning("action_interrupted", action_id=aid, action=rec.action, error=str(exc))
                return self.store.transition(
                    aid, "executing", "failed", error=str(exc), after=exc.after, t_done=utcnow()
                )
            except ActionError as exc:  # precondition raised before any write
                return self.store.transition(
                    aid, "executing", "failed", error=str(exc), undo=None, t_done=utcnow()
                )
            except Exception as exc:
                log.error("action_failed", action_id=aid, action=rec.action, target=target, error=str(exc))
                return self.store.transition(aid, "executing", "failed", error=str(exc), t_done=utcnow())
            return self.store.transition(aid, "executing", "done", after=after, t_done=utcnow())

    def rollback(self, action_id: str, retry: bool = False) -> RollbackRecord:
        """Undo an action; `retry` re-runs a stored undo whose `restored` is False (module docstring)."""
        rec = self.store.get(action_id)
        if rec is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"action {action_id} not found")
        stored = self.store.get_rollback(action_id)
        if stored is not None and not (retry and not stored.restored):
            return stored
        if stored is None:
            self._check_rollbackable(rec)
        with self.locks.hold(rec.target):
            current = self.store.get(action_id)
            if current is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, f"action {action_id} not found")
            rec = current
            stored = self.store.get_rollback(action_id)
            if stored is not None:
                # finished by a concurrent request while we waited for the lock (or retry of a failure)
                if not (retry and not stored.restored):
                    return stored
                return self._retry_undo(rec)
            self._check_rollbackable(rec)
            if not rec.dry_run:
                # Audited BEFORE the first undo write: recovery finishes the rollback after a crash.
                self.store.audit_event(action_id, "rollback", "rollback_started", {"from_state": rec.state})
            rb = run_undo(rec, self.actions[rec.action])
            try:
                self.store.transition(action_id, rec.state, "rolled_back", rollback=rb)
            except StateConflictError as exc:
                raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
            return rb

    def _retry_undo(self, rec: ActionRecord) -> RollbackRecord:
        """Under the target lock: a new undo attempt of a `rolled_back` row with `restored=False`."""
        if rec.state != "rolled_back" or rec.undo is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"action {rec.action_id} is {rec.state}; nothing to retry"
            )
        attempt = self.store.rollback_attempts(rec.action_id) + 1
        self.store.audit_event(rec.action_id, "rollback", "rollback_retry_started", {"attempt": attempt})
        rb = run_undo(rec, self.actions[rec.action])
        try:
            self.store.transition(rec.action_id, "rolled_back", "rolled_back", rollback=rb)
        except StateConflictError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        return rb

    @staticmethod
    def _check_rollbackable(rec: ActionRecord) -> None:
        if rec.state not in ("done", "failed"):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"action {rec.action_id} is {rec.state}; rollback needs done or failed",
            )
        if rec.undo is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"action {rec.action_id} ({rec.action}) has no undo"
            )


def create_app(
    store: ActionStore,
    writer: Writer,
    policy_cfg: PolicyConfig,
    token: str | None,
    *,
    read_token: str | None = None,
    dry_run_only: bool = False,
    run_recovery: bool = True,
) -> FastAPI:
    actuator = Actuator(
        store, build_actions(writer, policy_cfg), dry_run_only=dry_run_only, n_max=policy_cfg.n_max
    )
    policy_digest = policy_cfg.digest()
    version = package_version()
    if not token:
        log.warning("actuator_token_missing", detail="every protected endpoint will answer 401")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if run_recovery:
            actuator.recover()
        yield

    app = FastAPI(title="rcagent actuator", version=APP_VERSION, lifespan=lifespan)
    app.state.actuator = actuator

    def scope_of(creds: HTTPAuthorizationCredentials | None) -> str | None:
        """ "full", "read" or None. Both comparisons always run (no early exit on the first match)."""
        presented = (creds.credentials if creds is not None else "").encode()
        is_full = _token_matches(presented, token)
        is_read = _token_matches(presented, read_token)
        return "full" if is_full else "read" if is_read else None

    def unauthorized() -> HTTPException:
        return HTTPException(
            status.HTTP_401_UNAUTHORIZED, "invalid or missing bearer token", {"WWW-Authenticate": "Bearer"}
        )

    def require_full(creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> None:
        scope = scope_of(creds)
        if scope is None:
            raise unauthorized()
        if scope != "full":
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "read-only token: this endpoint needs ACTUATOR_TOKEN"
            )

    def require_read(creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> None:
        if scope_of(creds) is None:
            raise unauthorized()

    auth = [Depends(require_full)]  # cluster writes
    read_auth = [Depends(require_read)]  # control-plane reads + kill switch (enable-only, see below)

    @app.get("/health")
    def health() -> JSONResponse:
        return _health(actuator, version, policy_digest)

    @app.post("/actions", dependencies=auth, response_model=ActionRecord, status_code=status.HTTP_201_CREATED)
    def post_action(req: ActionRequest, response: Response) -> ActionRecord:
        try:
            rec, created = actuator.submit(req)
        except RecoveryPendingError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
        if not created:
            response.status_code = status.HTTP_200_OK
        return rec

    @app.post("/actions/{action_id}/rollback", dependencies=auth, response_model=RollbackRecord)
    def post_rollback(action_id: str, retry: Annotated[bool, Query()] = False) -> RollbackRecord:
        return actuator.rollback(action_id, retry=retry)

    @app.get("/actions/{action_id}", dependencies=read_auth, response_model=ActionRecord)
    def get_action(action_id: str) -> ActionRecord:
        rec = store.get(action_id)
        if rec is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"action {action_id} not found")
        return rec

    @app.get("/actions", dependencies=read_auth, response_model=list[ActionRecord])
    def list_actions(
        incident_id: Annotated[str | None, Query()] = None,
        since: Annotated[datetime | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=5000)] = DEFAULT_LIST_LIMIT,
    ) -> list[ActionRecord]:
        if since is not None and since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
        return store.list(incident_id=incident_id, since=since, limit=limit)

    @app.get("/kill-switch", dependencies=read_auth, response_model=KillSwitchState)
    def get_kill_switch() -> KillSwitchState:
        return store.kill_switch()

    # `read_auth` answers 401 before the body is validated; the scope decides what the body may do.
    @app.post("/kill-switch", dependencies=read_auth, response_model=KillSwitchState)
    def post_kill_switch(
        body: KillSwitchRequest, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
    ) -> KillSwitchState:
        """Read scope may only enable (stop the loop); disabling (resuming) needs the full token."""
        if not body.enabled and scope_of(creds) != "full":
            raise HTTPException(status.HTTP_403_FORBIDDEN, "read-only token may only enable the kill switch")
        return store.set_kill_switch(body.enabled, body.reason, body.changed_by)

    return app


def _health(actuator: Actuator, version: str, policy_digest: str) -> JSONResponse:
    """`/health` body: identity fields always, live state when the database answers (503 if not)."""
    store = actuator.store
    db_ok = store.ping()
    body: dict[str, Any] = {
        "status": "ok" if db_ok else "degraded",
        "db": db_ok,
        "dry_run_only": actuator.dry_run_only,
        "version": version,
        "policy_digest": policy_digest,
        "recovery_pending": len(actuator.pending_recovery),
    }
    if db_ok:
        body["kill_switch"] = store.kill_switch().model_dump(mode="json")
        body["open_actions"] = len(store.open_actions())
    return JSONResponse(body, status_code=200 if db_ok else 503)


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY


def app_from_env() -> FastAPI:
    """The service as configured by the environment (see the module docstring)."""
    configure_logging()
    store = ActionStore(
        os.environ.get("ACTUATOR_DB", DEFAULT_DB), schema=os.environ.get("ACTUATOR_DB_SCHEMA", "actuator")
    )
    writer = LazyK8sWriter(
        os.environ.get("KUBECONFIG_ACTUATOR", DEFAULT_KUBECONFIG),
        os.environ.get("BOUTIQUE_NAMESPACE", "boutique"),
    )
    return create_app(
        store,
        writer,
        PolicyConfig.load(),
        token=os.environ.get("ACTUATOR_TOKEN") or None,
        read_token=os.environ.get("ACTUATOR_READ_TOKEN") or None,
        dry_run_only=_env_flag("ACTUATOR_DRY_RUN_ONLY"),
    )


_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    """Module-level `app` for `uvicorn rcagent_actuator.app:app`, built from the environment on first
    access, so importing this module (tests, `create_app`) opens no database."""
    global _app  # noqa: PLW0603
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if _app is None:
        _app = app_from_env()
    return _app
