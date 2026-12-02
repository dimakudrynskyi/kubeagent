"""Deterministic fakes of the brain's dependencies, for unit tests (brain and runner integration).

Nothing here talks to a cluster, an LLM provider, the actuator or Django.

- `FakeClock`: wall clock + sleep that advances it; `monotonic()` ticks 10 ms per reading.
- `ScriptedSlo`: SLO series source returning one scripted sample per measurement.
- `StubTools`: tool box with two fixed specs; rule-compatible metrics / pod results.
- `FakeActuatorClient`: the actuator's state machine in memory (done / failed / refused / dry-run,
  idempotent keys, kill switch, rollback with 409 cases).
- `FakeDjango`: records approval requests and events.
- `ScriptedHub`: approval hub whose `wait` runs a callback (e.g. approve) or advances the clock.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd

from rcagent_brain.actuator_client import (
    ERR_BEFORE_UNAVAILABLE,
    ERR_KILL_SWITCH,
    ActuatorUnavailable,
    RollbackRefused,
)
from rcagent_core.agent.tools import ToolResult, canonical_json, digest_of
from rcagent_core.llm.base import ToolSpec
from rcagent_core.schemas import ActionRecord, ActionRequest, Decision, PolicyCheck, RollbackRecord

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)

Sample = Mapping[str, tuple[float, float]]  # service -> (p99 ms, error ratio)


class SimulatedCrash(BaseException):  # models a process death, not an error
    """Raised by fakes to simulate the brain process dying at a precise point."""


class FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self.now = start
        self.sleeps: list[float] = []
        self._mono = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return self.now

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self.sleeps.append(seconds)
            self.now += timedelta(seconds=seconds)

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += timedelta(seconds=seconds)

    def monotonic(self) -> float:
        with self._lock:
            self._mono += 0.01
            return self._mono


class ScriptedSlo:
    """One scripted sample per `build_slo_all` call (the last row of a 2-row frame)."""

    def __init__(self, samples: list[Sample]) -> None:
        self.samples = list(samples)
        self.windows: list[tuple[datetime, datetime]] = []

    def build_slo_all(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        self.windows.append((start, end))
        if not self.samples:
            raise RuntimeError("ScriptedSlo: no samples left")
        sample = self.samples.pop(0)
        row: dict[str, float] = {"time": end.timestamp(), "shed_rate_429": 0.0}
        for svc, (p99, err) in sample.items():
            row[f"{svc}_latency-99"] = p99
            row[f"{svc}_error"] = err
        stale = {k: (9999.0 if k != "time" else v - step_s) for k, v in row.items()}
        return pd.DataFrame([stale, row])


_SCHEMA = {"type": "object", "properties": {"service": {"type": "string"}}, "required": ["service"]}


class StubTools:
    """Two fixed specs (so a resumed session sees identical tool specs); results per tool:
    `metrics` for get_service_metrics, `pods` for get_pod_status (rules-compatible shapes)."""

    def __init__(
        self,
        scope: list[str],
        metrics: dict[str, Any] | None = None,
        pods: dict[str, Any] | None = None,
    ) -> None:
        self.scope = list(scope)
        self.metrics = metrics or {
            "cpu_fraction_of_limit": {"window": {"min": 0.9}, "now": 0.95},
            "memory_fraction_of_limit": {"now": 0.3},
        }
        self.pods = pods or {"pods": [], "deployment": {"revision": 3, "last_rollout_time": None}}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def specs(self) -> list[ToolSpec]:
        return [
            ToolSpec(name="get_service_metrics", description="metrics", input_schema=_SCHEMA),
            ToolSpec(name="get_pod_status", description="pods", input_schema=_SCHEMA),
        ]

    def call(self, name: str, args: Mapping[str, Any] | None) -> ToolResult:
        args = dict(args or {})
        self.calls.append((name, args))
        if name == "get_service_metrics":
            data: dict[str, Any] = dict(self.metrics)
        elif name == "get_pod_status":
            data = dict(self.pods)
        else:
            data = {"tool": name}
        data["service"] = args.get("service")
        text = canonical_json(data)
        return ToolResult(data=data, text=text, digest=digest_of(text), bytes=len(text.encode()))


UNDO_OP = {
    "rollback_deployment": "roll_forward",
    "scale_up": "scale_to_before",
    "traffic_limit": "remove_limit",
}


class FakeActuatorClient:
    """In-memory actuator.

    `outcomes[seq]`: "done" (default), "failed" (undo kept, like a failure after a write), "refused"
    (before_unavailable), "invalid" (validate failure: failed without undo, also in dry-run).
    `kill_switch_on` refuses every new action. `rollback_conflict` answers 409 on
    every rollback; a rollback of an action without undo or not done/failed is 409 too.
    `rollback_restored=False` answers 2xx with `restored=False`; `rollback_unavailable` raises
    `ActuatorUnavailable` on every rollback (unreachable / 5xx after the retries).
    `crash_after_submit` (seqs): raise `SimulatedCrash` once, after the record is stored.
    `gate`: submit waits for it (to hold a remediation open in HTTP tests).
    """

    def __init__(
        self,
        clock: Callable[[], datetime],
        outcomes: dict[int, str] | None = None,
        *,
        kill_switch_on: bool = False,
        rollback_conflict: bool = False,
        rollback_restored: bool = True,
        rollback_unavailable: bool = False,
        crash_after_submit: set[int] | None = None,
        gate: threading.Event | None = None,
        on_submit: Callable[[], None] | None = None,
    ) -> None:
        self.clock = clock
        self.outcomes = dict(outcomes or {})
        self.kill_switch_on = kill_switch_on
        self.rollback_conflict = rollback_conflict
        self.rollback_restored = rollback_restored
        self.rollback_unavailable = rollback_unavailable
        self.crash_after_submit = set(crash_after_submit or ())
        self.gate = gate
        self.on_submit = on_submit
        self.records: dict[str, ActionRecord] = {}
        self.keys: dict[tuple[str, int], str] = {}
        self.requests: list[ActionRequest] = []
        self.executions: list[ActionRequest] = []
        self.rollbacks: dict[str, RollbackRecord] = {}
        self.rollback_calls: list[str] = []
        self._lock = threading.Lock()

    def submit(self, req: ActionRequest) -> ActionRecord:
        if self.gate is not None:
            self.gate.wait(30)
        if self.on_submit is not None:
            self.on_submit()
        with self._lock:
            self.requests.append(req)
            key = (req.incident_id, req.seq)
            if key in self.keys:
                return self.records[self.keys[key]]
            rec = self._run(req)
            self.records[rec.action_id] = rec
            self.keys[key] = rec.action_id
        if req.seq in self.crash_after_submit:
            self.crash_after_submit.discard(req.seq)
            raise SimulatedCrash(f"brain died after actuator stored seq {req.seq}")
        return rec

    def _run(self, req: ActionRequest) -> ActionRecord:
        now = self.clock()
        base: dict[str, Any] = {
            "action_id": f"act-{len(self.records) + 1}",
            "incident_id": req.incident_id,
            "seq": req.seq,
            "action": req.action,
            "target": req.target,
            "params": req.params,
            "t_requested": now,
        }
        outcome = self.outcomes.get(req.seq, "done")
        if self.kill_switch_on:
            return ActionRecord(**base, state="refused", error=f"{ERR_KILL_SWITCH} enabled", t_done=now)
        if outcome == "refused":
            return ActionRecord(
                **base, state="refused", error=f"{ERR_BEFORE_UNAVAILABLE} cluster unreachable", t_done=now
            )
        undo = {"op": UNDO_OP[req.action]} if req.action in UNDO_OP else None
        before = {"replicas": 1}
        if outcome == "invalid":  # `validate` rejected it after "before": failed, no undo, both modes
            return ActionRecord(
                **base,
                state="failed",
                before=before,
                error="invalid: at max_replicas",
                t_before_recorded=now,
                t_done=now,
            )
        if req.mode == "dry-run":
            return ActionRecord(
                **base,
                state="done",
                before=before,
                undo=undo,
                dry_run=True,
                t_before_recorded=now,
                t_done=now,
            )
        self.executions.append(req)
        if outcome == "failed":
            return ActionRecord(
                **base,
                state="failed",
                before=before,
                undo=undo,
                error="boom",
                t_before_recorded=now,
                t_done=now,
            )
        return ActionRecord(
            **base,
            state="done",
            before=before,
            after={"replicas": 2},
            undo=undo,
            t_before_recorded=now,
            t_done=now,
        )

    def get_action(self, action_id: str) -> ActionRecord:
        with self._lock:
            return self.records[action_id]

    def rollback(self, action_id: str) -> RollbackRecord:
        with self._lock:
            self.rollback_calls.append(action_id)
            if self.rollback_unavailable:
                raise ActuatorUnavailable(f"POST /actions/{action_id}/rollback: HTTP 503: unavailable")
            if action_id in self.rollbacks:
                return self.rollbacks[action_id]
            rec = self.records[action_id]
            if self.rollback_conflict or rec.undo is None or rec.state not in ("done", "failed"):
                raise RollbackRefused(f"action {action_id} ({rec.action}) has no undo or is {rec.state}")
            now = self.clock()
            rb = RollbackRecord(action_id=action_id, t_start=now, t_end=now, restored=self.rollback_restored)
            self.rollbacks[action_id] = rb
            self.records[action_id] = rec.model_copy(update={"state": "rolled_back"})
            return rb

    def kill_switch(self) -> dict[str, Any]:
        return {"enabled": self.kill_switch_on}


class FakeDjango:
    def __init__(self, expires_at: datetime | None = None, approval_id: int = 7) -> None:
        self.expires_at = expires_at
        self.approval_id = approval_id
        self.approvals: list[dict[str, Any]] = []
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def request_approval(
        self, run_id: str, decision_seq: int, decision: Decision, policy_check: PolicyCheck | None
    ) -> dict[str, Any] | None:
        self.approvals.append({"run_id": run_id, "decision_seq": decision_seq, "decision": decision})
        body: dict[str, Any] = {"id": self.approval_id, "status": "pending"}
        if self.expires_at is not None:
            body["expires_at"] = self.expires_at.isoformat()
        return body

    def event(self, run_id: str, stage: str, detail: dict[str, Any]) -> None:
        self.events.append((run_id, stage, detail))

    def stages(self) -> list[str]:
        return [s for _, s, _ in self.events]


class ScriptedHub:
    """`wait` calls `on_wait(run_id, timeout)` if set, else advances `clock` by `timeout`."""

    def __init__(self, clock: FakeClock, on_wait: Callable[[str, float], None] | None = None) -> None:
        self.clock = clock
        self.on_wait = on_wait
        self.waits: list[float] = []
        self.notified: list[str] = []

    def wait(self, run_id: str, timeout: float) -> None:
        self.waits.append(timeout)
        if self.on_wait is not None:
            self.on_wait(run_id, timeout)
        else:
            self.clock.advance(timeout)

    def notify(self, run_id: str) -> None:
        self.notified.append(run_id)
