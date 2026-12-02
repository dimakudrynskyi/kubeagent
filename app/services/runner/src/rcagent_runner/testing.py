"""Deterministic fakes of the runner's dependencies, for unit tests (runner, runner API).

Nothing here talks to a cluster, Prometheus, an LLM, the brain or the actuator.

- `Clock`: wall clock + sleep that advances it.
- `FakeFault`: records inject / reinject (with the pods it was bound to) / cleanup.
- `FakePods`: scripted pod signatures of the target.
- `FakeBuilder`, `FakeDetector`, `FakeLocalizer`: telemetry, detector and localizer stand-ins.
- `make_deps(...)`: `IncidentDeps` wired with the fakes and the real policy / LLM configs.
- `result_with(...)`: a `RemediateResult` with the given actions (state, dry-run) and outcome.
- `record(...)`: a synthetic `IncidentRecord` (export and statistics tests).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from rcagent_brain.models import RemediateRequest, RemediateResult
from rcagent_core.detector import DetectorConfig
from rcagent_core.llm.base import load_llms
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import (
    ActionRecord,
    AgentTrace,
    Baseline,
    Decision,
    Detection,
    GroundTruth,
    IncidentRecord,
    Load,
    Outcome,
    RankedService,
    Ranking,
    RollbackRecord,
    Scenario,
    Versions,
)
from rcagent_core.store import RunStore
from rcagent_runner.baseline import HealthResult
from rcagent_runner.incident import ExperimentConfig, IncidentDeps
from rcagent_runner.state import ActiveFaultStore

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
CONFIGS = Path(__file__).resolve().parents[4] / "configs"
SCENARIO = Scenario(id="cpu_stress-cartservice", fault_type="cpu_stress", target="cartservice", params={})


class Clock:
    def __init__(self, start: datetime = T0) -> None:
        self.t = start

    def now(self) -> datetime:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += timedelta(seconds=s)


class FakeFault:
    def __init__(self, scenario: Scenario = SCENARIO, fail_inject: bool = False) -> None:
        self.scenario = scenario
        self.last_ground_truth: GroundTruth | None = None
        self.cleaned = False
        self.fail_inject = fail_inject
        self.reinjections: list[list[str] | None] = []

    def inject(self, run_id: str) -> GroundTruth:
        if self.fail_inject:
            raise RuntimeError("chaos mesh down")
        self.last_ground_truth = GroundTruth(
            fault_type=self.scenario.fault_type,
            target=self.scenario.target,
            t_inject=T0,
            chaos_object="StressChaos/rc-x",
        )
        return self.last_ground_truth

    def reinject(self, pods: list[str] | None = None) -> str | None:
        self.reinjections.append(pods)
        return f"StressChaos/rc-r{len(self.reinjections)}"

    def is_active(self) -> bool:
        return self.last_ground_truth is not None and not self.cleaned

    def cleanup(self) -> None:
        self.cleaned = True

    def describe(self) -> dict[str, Any]:
        return {}


class FakePods:
    def __init__(self, signatures: set[str] | None = None) -> None:
        self.current = set(signatures or {"cartservice-abc-12345#0"})

    def pod_signatures(self, service: str) -> set[str]:
        return set(self.current)


class FakeBuilder:
    def __init__(self) -> None:
        self.builds: list[tuple[datetime, datetime]] = []

    def build(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        self.builds.append((start, end))
        n = int((end - start).total_seconds() // step_s) + 1
        return pd.DataFrame({"time": [int(start.timestamp()) + i * step_s for i in range(n)]})

    def build_slo(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        return pd.DataFrame(
            {"time": [0], "frontend_latency-99": [50.0], "frontend_error": [0.0], "frontend_rps": [5.0]}
        )


class FakeDetector:
    timeout = False
    instances: list[FakeDetector] = []  # noqa: RUF012  (test spy)

    def __init__(self, builder: Any, cfg: DetectorConfig, baseline: Baseline) -> None:
        self.cfg = cfg
        self.history_start: datetime | None = None
        FakeDetector.instances.append(self)

    def wait_for_incident(self, t_start: datetime, deadline: datetime) -> Detection:
        if self.timeout:
            return Detection(t_detect=deadline, trigger="timeout", latency_s=None)
        t = t_start + timedelta(seconds=45)
        return Detection(
            t_detect=t,
            trigger="bocpd_and_slo",
            bocpd_index=58,
            t_change_estimate=t_start + timedelta(seconds=15),
            latency_s=45.0,
        )


class TimeoutDetector(FakeDetector):
    timeout = True


class FakeLocalizer:
    def __init__(self) -> None:
        self.calls: list[int] = []

    def rank(self, matrix: pd.DataFrame, anomaly_index: int) -> Ranking:
        self.calls.append(anomaly_index)
        return Ranking(
            version="0.2.2",
            window_from=T0,
            window_to=T0,
            anomaly_index=anomaly_index,
            ranks=[
                RankedService(service="frontend", score=3.0),
                RankedService(service="cartservice", score=2.0),
            ],
        )


# a clean window long before the injection: no clean-gap wait, no window clamp
BASELINE = Baseline(
    t_from=T0 - timedelta(minutes=20),
    t_to=T0 - timedelta(minutes=15),
    p99_ms={"frontend": 100.0},
    error_rate={},
    rps={},
)


def make_deps(
    tmp_path: Path, clock: Clock, localizer: FakeLocalizer | None = None, **overrides: Any
) -> IncidentDeps:
    deps = IncidentDeps(
        builder=FakeBuilder(),  # type: ignore[arg-type]
        pods=FakePods(),
        localizer=localizer or FakeLocalizer(),  # type: ignore[arg-type]
        store=RunStore(tmp_path),
        active=ActiveFaultStore(tmp_path),
        detector_cfg=DetectorConfig(),
        experiment_cfg=ExperimentConfig(load=Load(users=20, rate=2), observe_seconds=10),
        detector_factory=FakeDetector,  # type: ignore[arg-type]
        # a fresh, healthy window ending now (as `measure_stable_baseline` measures it)
        baseline_fn=lambda b, m: (
            BASELINE.model_copy(update={"t_from": clock.now() - timedelta(minutes=m), "t_to": clock.now()}),
            [],
        ),
        health_fn=lambda b, base, cfg: HealthResult(True, 40.0, []),
        clock=clock.now,
        sleep=clock.sleep,
        config_snapshot={"detector": {"window_minutes": 15}},
        keeper_poll_seconds=3600.0,  # the keeper thread polls once; tests drive check_once directly
        policy=PolicyConfig.load(CONFIGS / "policy.yaml"),
        llms=load_llms(CONFIGS / "llms.yaml"),
    )
    for k, v in overrides.items():
        setattr(deps, k, v)
    return deps


def action(
    action_id: str,
    name: str,
    target: str = "cartservice",
    *,
    state: str = "done",
    dry_run: bool = False,
    t: datetime = T0,
    undo: bool | None = None,
) -> ActionRecord:
    return ActionRecord(
        action_id=action_id,
        incident_id="x",
        seq=int(action_id.rsplit("-", 1)[-1]) if action_id.rsplit("-", 1)[-1].isdigit() else 1,
        action=name,  # type: ignore[arg-type]
        target=target,
        state=state,  # type: ignore[arg-type]
        t_requested=t,
        dry_run=dry_run,
        undo=({"op": "x"} if name != "restart_pod" else None)
        if undo is None
        else ({"op": "x"} if undo else None),
    )


def result_with(
    req: RemediateRequest,
    actions: list[ActionRecord] | None = None,
    *,
    outcome: Outcome | None = None,
    target: str = "cartservice",
    cost_usd: float = 0.01,
) -> RemediateResult:
    t_rec = T0 + timedelta(seconds=300)
    agent = None
    if req.configuration != "g":
        agent = AgentTrace(
            provider="fake",
            model="fake-v1",
            prompts_version="test",
            temperature=0,
            max_tokens=100,
            tokens_in=1000,
            tokens_out=200,
            cost_usd=cost_usd,
            decision=Decision(
                target=target, fault_hypothesis="cpu_saturation", action="scale_up", evidence=["#1"]
            ),
            decisions=[
                Decision(target=target, fault_hypothesis="cpu_saturation", action="scale_up", evidence=["#1"])
            ],
        )
    return RemediateResult(
        run_id=req.run_id,
        configuration=req.configuration,
        mode=req.mode,
        agent=agent,
        actions=actions or [],
        outcome=outcome
        or Outcome(status="completed", recovered=req.mode != "dry-run" or None, t_recovered=t_rec),
        notes=["brain note"],
        config={"brain": {"configuration": req.configuration}, "policy": req.policy.model_dump(mode="json")},
        t_start=T0,
        t_end=T0,
    )


class FakeActuator:
    """The runner's actuator view: `actions` is its audit list (per incident id: all of them);
    `rollback` records the call, fails for ids in `fail`, answers restored=False for `not_restored`."""

    def __init__(
        self,
        actions: list[ActionRecord] | None = None,
        *,
        fail: set[str] | None = None,
        not_restored: set[str] | None = None,
        list_error: bool = False,
    ) -> None:
        self.actions = list(actions or [])
        self.calls: list[str] = []
        self.listed: list[str] = []
        self.fail = set(fail or ())
        self.not_restored = set(not_restored or ())
        self.list_error = list_error

    def list_actions(self, incident_id: str) -> list[ActionRecord]:
        self.listed.append(incident_id)
        if self.list_error:
            raise RuntimeError("actuator unreachable")
        return list(self.actions)

    def rollback(self, action_id: str) -> RollbackRecord:
        self.calls.append(action_id)
        if action_id in self.fail:
            raise RuntimeError("actuator down")
        return RollbackRecord(
            action_id=action_id, t_start=T0, t_end=T0, restored=action_id not in self.not_restored
        )


def record(
    configuration: str,
    *,
    llm: str | None = None,
    fault: str = "cpu_stress",
    target: str = "cartservice",
    seq: int = 1,
    status: str = "completed",
    recovered: bool | None = None,
    mttr_s: float | None = None,
    actions: list[Any] | None = None,
    rank: list[str] | None = None,
    agent_target: str | None = None,
    escalation: str | None = None,
    stage2: bool = False,
    **extra: Any,
) -> IncidentRecord:
    sc = Scenario(id=f"{fault}-{target}", fault_type=fault, target=target)  # type: ignore[arg-type]
    gt = GroundTruth(fault_type=fault, target=target, t_inject=T0)  # type: ignore[arg-type]
    ranking = None
    if rank is not None:
        ranks = [RankedService(service=s, score=1.0) for s in rank]
        ranking = Ranking(version="x", window_from=T0, window_to=T0, anomaly_index=0, ranks=ranks)
    agent = None
    if agent_target is not None:
        d = Decision(target=agent_target, fault_hypothesis="cpu_saturation", action="scale_up")
        agent = AgentTrace(
            provider="anthropic",
            model="m",
            prompts_version="p",
            temperature=None,
            max_tokens=1,
            tokens_in=1000,
            tokens_out=100,
            cost_usd=0.02,
            decision=Decision(abstain=True),
            decisions=[d, Decision(abstain=True)],
        )
    snapshot: dict[str, Any] = {} if stage2 else {"run": {"configuration": configuration, "llm": llm}}
    t_rec = T0 + timedelta(seconds=mttr_s) if mttr_s is not None else None
    return IncidentRecord(
        run_id=f"r-{configuration}-{llm}-{fault}-{target}-{seq}-{status}",
        experiment_id="synthetic",
        configuration=configuration,  # type: ignore[arg-type]
        seed=1,
        seq=seq,
        scenario=sc,
        versions=Versions(rcagent_core="0", baro="0", git_commit="abc"),
        load=Load(users=20, rate=2),
        config_snapshot=snapshot,
        ground_truth=gt,
        detection=Detection(t_detect=T0 + timedelta(seconds=40), trigger="bocpd_and_slo", latency_s=40.0),
        ranking=ranking,
        agent=agent,
        actions=actions or [],
        outcome=Outcome(
            status=status,  # type: ignore[arg-type]
            recovered=recovered,
            t_recovered=t_rec,
            escalated=escalation is not None,
            escalation_reason=escalation,
        ),
        **extra,
    )
