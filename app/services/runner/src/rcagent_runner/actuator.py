"""The runner's view of the actuator: its audit list and the undo used to restore the stand.

The runner never executes actions; it only reads `GET /actions?incident_id=<run_id>` and calls
`POST /actions/{id}/rollback` at cleanup (Bearer `ACTUATOR_TOKEN`, the full token: rollback is a
cluster write). The actuator's own list is authoritative for what was applied during an incident —
also when the brain crashed or timed out and its result never reached the runner.

Stand-restore rule (`undo_candidates`): undo every non-dry-run action that is still applied —
state `done`, or `failed` with a recorded undo (a failure after a write) — whose action is
`scale_up` or `traffic_limit`, or `rollback_deployment` unless it rolled back the ground-truth target
of a bad_deploy fault (that rollback removed the fault itself; the fault cleanup restores the
template, ADR-011). `restart_pod` has no undo; `rolled_back` actions are already undone.
"""

from __future__ import annotations

import os
from typing import Any, Protocol

import httpx

from rcagent_core.schemas import ActionRecord, GroundTruth, RollbackRecord

DEFAULT_ACTUATOR_URL = "http://127.0.0.1:8011"
UNDONE_AT_CLEANUP: tuple[str, ...] = ("scale_up", "traffic_limit", "rollback_deployment")


class ActuatorOps(Protocol):
    def list_actions(self, incident_id: str) -> list[ActionRecord]: ...

    def rollback(self, action_id: str) -> RollbackRecord: ...


class ActuatorError(RuntimeError):
    pass


class RunnerActuator:
    """HTTP client; `transport` is a test hook. Rollback may take minutes (rollout waits)."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        rollback_timeout_s: float = 660.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        base_url = base_url or os.environ.get("ACTUATOR_URL") or DEFAULT_ACTUATOR_URL
        token = token if token is not None else os.environ.get("ACTUATOR_TOKEN")
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"} if token else {},
            timeout=15.0,
            transport=transport,
            trust_env=False,
        )
        self.rollback_timeout_s = rollback_timeout_s

    def list_actions(self, incident_id: str) -> list[ActionRecord]:
        resp = self._http.get("/actions", params={"incident_id": incident_id, "limit": 1000})
        if resp.status_code != 200:
            raise ActuatorError(f"GET /actions: HTTP {resp.status_code}: {resp.text[:200]}")
        body: list[dict[str, Any]] = resp.json()
        return [ActionRecord.model_validate(a) for a in body]

    def rollback(self, action_id: str) -> RollbackRecord:
        resp = self._http.post(f"/actions/{action_id}/rollback", timeout=self.rollback_timeout_s)
        if resp.status_code != 200:
            raise ActuatorError(
                f"POST /actions/{action_id}/rollback: HTTP {resp.status_code}: {resp.text[:200]}"
            )
        return RollbackRecord.model_validate(resp.json())

    def health(self) -> bool:
        try:
            return self._http.get("/health", timeout=5.0).status_code == 200
        except httpx.HTTPError:
            return False

    def health_info(self) -> dict[str, Any]:
        """The `/health` body (status, db, kill_switch, open_actions, policy_digest, version);
        `ActuatorError` when unreachable or not 200."""
        try:
            resp = self._http.get("/health", timeout=5.0)
        except httpx.HTTPError as exc:
            raise ActuatorError(f"GET /health: {type(exc).__name__}: {exc}") from exc
        if resp.status_code != 200:
            raise ActuatorError(f"GET /health: HTTP {resp.status_code}: {resp.text[:200]}")
        body: dict[str, Any] = resp.json()
        return body


def actuator_ready_problems(health: dict[str, Any], policy_digest: str) -> list[str]:
    """Why the actuator must not serve a matrix (empty = ready): not `ok`, open actions left from an
    earlier run, kill switch on, or a policy other than the runner's (started before a policy.yaml
    edit: restart the actuator)."""
    problems: list[str] = []
    if health.get("status") != "ok":
        problems.append(f"status {health.get('status')!r}")
    open_actions = health.get("open_actions")
    if open_actions != 0:
        problems.append(f"open_actions={open_actions} (an earlier action never finished: inspect /actions)")
    ks = health.get("kill_switch") or {}
    if not isinstance(ks, dict) or ks.get("enabled") is not False:
        problems.append(
            f"kill switch is on or unknown ({ks.get('reason', '') if isinstance(ks, dict) else ks})"
        )
    theirs = health.get("policy_digest")
    if theirs != policy_digest:
        problems.append(
            f"policy digest {str(theirs)[:12]} != runner {policy_digest[:12]}: restart the actuator "
            "(it loaded another configs/policy.yaml)"
        )
    return problems


def undo_candidates(actions: list[ActionRecord], gt: GroundTruth | None) -> list[ActionRecord]:
    """Actions still applied that the runner undoes at cleanup (see the module docstring)."""
    out: list[ActionRecord] = []
    for a in sorted(actions, key=lambda x: (x.seq, x.t_requested), reverse=True):  # latest first
        if a.dry_run or a.action not in UNDONE_AT_CLEANUP:
            continue
        if not (a.state == "done" or (a.state == "failed" and a.undo is not None)):
            continue
        if (
            a.action == "rollback_deployment"
            and gt is not None
            and gt.fault_type == "bad_deploy"
            and a.target == gt.target
        ):
            continue  # removed the fault itself; the bad_deploy cleanup restores the template
        out.append(a)
    return out
