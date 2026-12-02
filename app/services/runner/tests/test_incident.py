"""Incident loop with fake fault / detector / localizer / telemetry (no cluster)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from rcagent_core.detector import DetectorConfig
from rcagent_core.schemas import Baseline, Detection, GroundTruth, Load, RankedService, Ranking, Scenario
from rcagent_core.store import RunStore
from rcagent_runner.baseline import HealthResult
from rcagent_runner.incident import (
    ExperimentConfig,
    IncidentDeps,
    PreflightError,
    in_place_restarts,
    run_incident,
)
from rcagent_runner.keeper import KeeperEvent
from rcagent_runner.state import ActiveFault, ActiveFaultStore

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
SCENARIO = Scenario(id="cpu_stress-cartservice", fault_type="cpu_stress", target="cartservice", params={})


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def now(self) -> datetime:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += timedelta(seconds=s)


class FakeFault:
    def __init__(self, fail_inject: bool = False) -> None:
        self.scenario = SCENARIO
        self.last_ground_truth: GroundTruth | None = None
        self.cleaned = False
        self.fail_inject = fail_inject

    def inject(self, run_id: str) -> GroundTruth:
        if self.fail_inject:
            raise RuntimeError("chaos mesh down")
        self.last_ground_truth = GroundTruth(
            fault_type="cpu_stress", target="cartservice", t_inject=T0, chaos_object="StressChaos/rc-x"
        )
        return self.last_ground_truth

    def reinject(self, pods: list[str] | None = None) -> str | None:
        return None

    def is_active(self) -> bool:
        return self.last_ground_truth is not None and not self.cleaned

    def cleanup(self) -> None:
        self.cleaned = True

    def describe(self) -> dict[str, Any]:
        return {}


class FakePods:
    def pod_signatures(self, service: str) -> set[str]:
        return {f"{service}-abc-12345"}


class FakeBuilder:
    def build(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        n = int((end - start).total_seconds() // step_s) + 1
        return pd.DataFrame({"time": [int(start.timestamp()) + i * step_s for i in range(n)]})

    def build_slo(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        return pd.DataFrame(
            {"time": [0], "frontend_latency-99": [50.0], "frontend_error": [0.0], "frontend_rps": [5.0]}
        )


class FakeDetector:
    def __init__(self, builder: Any, cfg: DetectorConfig, baseline: Baseline) -> None:
        self.cfg = cfg

    def wait_for_incident(self, t_start: datetime, deadline: datetime) -> Detection:
        t = t_start + timedelta(seconds=45)
        return Detection(
            t_detect=t,
            trigger="bocpd_and_slo",
            bocpd_index=58,
            t_change_estimate=t_start + timedelta(seconds=15),
            latency_s=45.0,
        )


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


def make_deps(tmp_path: Path, clock: Clock, localizer: FakeLocalizer) -> IncidentDeps:
    # a clean window long before the injection: no clean-gap wait, no window clamp
    baseline = Baseline(
        t_from=T0 - timedelta(minutes=20),
        t_to=T0 - timedelta(minutes=15),
        p99_ms={"frontend": 100.0},
        error_rate={},
        rps={},
    )
    return IncidentDeps(
        builder=FakeBuilder(),  # type: ignore[arg-type]
        pods=FakePods(),
        localizer=localizer,  # type: ignore[arg-type]
        store=RunStore(tmp_path),
        active=ActiveFaultStore(tmp_path),
        detector_cfg=DetectorConfig(),
        experiment_cfg=ExperimentConfig(load=Load(users=20, rate=2), observe_seconds=10),
        detector_factory=FakeDetector,  # type: ignore[arg-type]
        baseline_fn=lambda b, m: (baseline, []),
        health_fn=lambda b, base, cfg: HealthResult(True, 40.0, []),
        clock=clock.now,
        sleep=clock.sleep,
        config_snapshot={"detector": {"window_minutes": 15}},
    )


def test_incident_completes_and_records_everything(tmp_path: Path) -> None:
    clock, localizer, fault = Clock(), FakeLocalizer(), FakeFault()
    deps = make_deps(tmp_path, clock, localizer)
    record = run_incident(SCENARIO, fault, deps, experiment_id="unit", configuration="a", seed=1, seq=1)  # type: ignore[arg-type]

    assert record.outcome.status == "completed"
    assert record.ground_truth is not None and record.ground_truth.target == "cartservice"
    assert record.detection is not None and record.detection.trigger == "bocpd_and_slo"
    assert record.ranking is not None and record.ranking.rank_of("cartservice") == 2
    # window = [t_detect - 15 min; t_detect + 60 s] at 15 s; the scorer split sits at the estimated change
    # time (t_inject + 15 s): (15 min - 45 s + 15 s) / 15 s = 58 rows after the window start
    assert localizer.calls == [58]
    assert fault.cleaned
    assert record.cleanup is not None and record.cleanup.healthy_after_s == 40.0
    assert record.config_snapshot == {"detector": {"window_minutes": 15}}
    assert deps.store.exists("unit", record.run_id)
    assert deps.active.all() == []


def test_injection_failure_is_recorded_and_cleanup_still_runs(tmp_path: Path) -> None:
    clock, localizer = Clock(), FakeLocalizer()
    fault = FakeFault(fail_inject=True)
    record = run_incident(
        SCENARIO,
        fault,
        make_deps(tmp_path, clock, localizer),
        experiment_id="unit",
        configuration="a",
        seed=1,
        seq=2,
    )  # type: ignore[arg-type]
    assert record.outcome.status == "error"
    assert "chaos mesh down" in (record.outcome.reason or "")
    assert record.ground_truth is None and record.ranking is None
    assert fault.cleaned  # inject() was attempted: a half-created chaos object is removed too
    assert localizer.calls == []


def test_preflight_refuses_when_a_fault_is_active(tmp_path: Path) -> None:
    clock, localizer = Clock(), FakeLocalizer()
    deps = make_deps(tmp_path, clock, localizer)
    deps.active.save(ActiveFault(run_id="stale", scenario=SCENARIO, t_inject=T0))
    with pytest.raises(PreflightError, match="active faults"):
        run_incident(SCENARIO, FakeFault(), deps, experiment_id="unit", configuration="a", seed=1, seq=3)  # type: ignore[arg-type]
    assert list(deps.store.iter_records("unit")) == []  # nothing injected, no record


def test_in_place_restarts_trigger_rollout_restart_but_rollouts_do_not() -> None:
    oom = KeeperEvent(T0, "pods_changed", {"new": ["cart-abc-1#7"], "gone": ["cart-abc-1#6"]})
    rollout = KeeperEvent(T0, "pods_changed", {"new": ["cart-def-2#0"], "gone": ["cart-abc-1#0"]})
    other = KeeperEvent(T0, "reinjected", {"chaos_object": "StressChaos/x"})
    assert in_place_restarts([oom, oom, rollout, other]) == 2
    assert in_place_restarts([rollout]) == 0


class RestartingPods:
    """Each poll reports the same pod with one more restart (OOM kill loop)."""

    def __init__(self) -> None:
        self.calls = 0

    def pod_signatures(self, service: str) -> set[str]:
        self.calls += 1
        return {f"{service}-abc-12345#{self.calls}"}


def test_cleanup_restarts_target_after_in_place_restarts(tmp_path: Path) -> None:
    clock = Clock()
    deps = make_deps(tmp_path, clock, FakeLocalizer())
    deps.pods = RestartingPods()
    restarted: list[str] = []
    deps.restart_target = lambda name: restarted.append(name) or 1
    record = run_incident(SCENARIO, FakeFault(), deps, experiment_id="unit", configuration="a", seed=1, seq=4)  # type: ignore[arg-type]
    assert record.outcome.status == "completed"
    assert restarted == ["cartservice"]
    assert any(n.startswith("rollout restart of cartservice") for n in record.cleanup.notes)  # type: ignore[union-attr]
