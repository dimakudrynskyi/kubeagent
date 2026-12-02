"""Stage 3 incident loop: brain integration, keeper freeze, revision snapshot, cleanup undo (fakes only)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from rcagent_brain.models import RemediateRequest, RemediateResult
from rcagent_core.schemas import Outcome, Scenario, remediation_metrics_for
from rcagent_runner.baseline import HealthResult
from rcagent_runner.brain_client import BrainError, FakeBrainClient
from rcagent_runner.incident import (
    BaselineCache,
    ExperimentConfig,
    PreflightError,
    cleanup_problems,
    run_incident,
)
from rcagent_runner.testing import (
    SCENARIO,
    T0,
    Clock,
    FakeActuator,
    FakeFault,
    FakeLocalizer,
    FakePods,
    TimeoutDetector,
    action,
    make_deps,
    result_with,
)


def scale_up_recovered(req: RemediateRequest) -> RemediateResult:
    return result_with(req, [action("act-1", "scale_up")])


def run(tmp_path: Path, configuration: str, brain: FakeBrainClient | None, **kw: Any) -> Any:
    clock = kw.pop("clock", Clock())
    localizer = kw.pop("localizer", FakeLocalizer())
    fault = kw.pop("fault", FakeFault())
    deps = kw.pop("deps", None) or make_deps(tmp_path, clock, localizer)
    record = run_incident(
        kw.pop("scenario", SCENARIO),
        fault,
        deps,
        experiment_id="unit",
        configuration=configuration,  # type: ignore[arg-type]
        seed=1,
        seq=kw.pop("seq", 1),
        llm=kw.pop("llm", "claude"),
        mode=kw.pop("mode", "auto"),
        brain=brain,
        **kw,
    )
    return record, deps, fault, localizer


def test_full_merges_the_brain_result_into_the_record(tmp_path: Path) -> None:
    brain = FakeBrainClient(scale_up_recovered)
    actuator = FakeActuator([action("act-1", "scale_up")])
    clock = Clock()
    deps = make_deps(tmp_path, clock, actuator=actuator, revisions=lambda: {"cartservice": 4, "frontend": 2})
    record, deps, fault, _ = run(tmp_path, "full", brain, deps=deps, clock=clock)

    assert record.outcome.status == "completed" and record.outcome.recovered is True
    assert [a.action for a in record.actions] == ["scale_up"]
    assert record.agent is not None and record.agent.cost_usd == 0.01
    assert record.llm is not None and record.llm.model == "claude-sonnet-5-5"
    assert record.mode == "auto"
    assert record.run_id.endswith("-cpu_stress-cartservice-full-claude-01")
    assert set(record.timings) >= {"t_ranked", "t_remediation_start", "t_remediation_end", "t_cleanup_end"}
    assert record.timings["t_ranked"] <= record.timings["t_remediation_start"]
    # the request: ranking passed, deadline = t_inject + 1200 s, revisions passed, run id shared
    (req,) = brain.requests
    assert req.ranking is not None and req.run_id == record.run_id
    assert req.deadline_at == T0 + timedelta(seconds=1800)
    assert req.limits.remediation_timeout_seconds == 1800
    assert req.revisions_at_start == {"cartservice": 4, "frontend": 2}
    assert record.revisions_at_start == {"cartservice": 4, "frontend": 2}
    # snapshot: runner keys kept, brain config merged, policy at the top level (E_C reads it)
    snap = record.config_snapshot
    assert snap["detector"] == {"window_minutes": 15}
    assert snap["brain"] == {"configuration": "full", "slo_window": None}  # fake builder has none
    assert snap["policy"]["allowed"]["cpu_stress"] == ["scale_up", "restart_pod", "traffic_limit"]
    assert snap["run"] == {
        "configuration": "full",
        "llm": "claude",
        "mode": "auto",
        "brain": "fake",
        "post_detection_wait_s": 60,
        "clean_gap_s": 300,
    }
    assert "brain note" in record.notes
    # MTTR from the record (t_recovered - t_inject)
    assert remediation_metrics_for(record).mttr_s == 300.0
    # cleanup: the scale_up left applied (per the actuator's list) was undone, not a method rollback
    assert actuator.listed == [record.run_id] and actuator.calls == ["act-1"]
    assert record.rollbacks == []
    assert record.cleanup is not None and record.cleanup.undone_actions[0]["action"] == "scale_up"
    assert fault.cleaned and deps.active.all() == []
    # (full) does not observe: no observe_seconds sleep after the remediation
    # window clamped to the clean period (the fresh 5 min baseline window): split at t_inject + 15 s
    assert deps.localizer.calls == [21]  # type: ignore[attr-defined]


def test_experiment_yaml_t_max_and_remediation_timeout() -> None:
    """ADR-025: T_max_incident = 1800 s; the brain's own cap equals it (and starts later), so
    deadline_at = t_inject + 1800 s governs for every configuration."""
    cfg = ExperimentConfig.load_yaml(Path(__file__).resolve().parents[3] / "configs" / "experiment.yaml")
    assert (cfg.t_max_incident_seconds, cfg.remediation_timeout_seconds) == (1800, 1800)


def test_configuration_a_is_unchanged_and_never_calls_the_brain(tmp_path: Path) -> None:
    record, _, _, localizer = run(tmp_path, "a", None, llm="claude")
    assert record.outcome.status == "completed" and record.outcome.recovered is None
    assert record.llm is None and record.mode is None and record.agent is None and record.actions == []
    assert record.config_snapshot == {"detector": {"window_minutes": 15}}  # as in Stage 2
    assert record.run_id.endswith("-cpu_stress-cartservice-a-01")
    assert localizer.calls == [21]
    assert not any(e["kind"] == "frozen" for e in record.fault_events)


def test_configuration_b_never_passes_a_ranking(tmp_path: Path) -> None:
    brain = FakeBrainClient(scale_up_recovered)
    record, _, _, localizer = run(tmp_path, "b", brain)
    (req,) = brain.requests
    assert req.configuration == "b" and req.ranking is None
    assert record.ranking is None and localizer.calls == []  # no localizer in (b)
    assert record.outcome.recovered is True


def test_v_is_dry_run_and_g_has_no_llm(tmp_path: Path) -> None:
    brain = FakeBrainClient(lambda req: result_with(req, [action("act-1", "scale_up", dry_run=True)]))
    rec_v, _, _, _ = run(tmp_path, "v", brain, mode="auto", seq=1)
    assert brain.requests[-1].mode == "dry-run" and rec_v.mode == "dry-run"
    assert rec_v.outcome.recovered is None
    rec_g, _, _, _ = run(tmp_path, "g", brain, llm="claude", seq=2)
    assert brain.requests[-1].llm is None and rec_g.llm is None
    assert rec_g.run_id.endswith("-cpu_stress-cartservice-g-02")


def test_keeper_freezes_right_before_the_brain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import rcagent_runner.incident as incident_mod  # noqa: PLC0415

    keepers: list[Any] = []

    class SpyKeeper(incident_mod.FaultKeeper):
        def __init__(self, *a: Any, **k: Any) -> None:
            super().__init__(*a, **k)
            keepers.append(self)

    monkeypatch.setattr(incident_mod, "FaultKeeper", SpyKeeper)
    frozen_at_call: list[frozenset[str] | None] = []

    def respond(req: RemediateRequest) -> RemediateResult:
        frozen_at_call.append(keepers[0].frozen)
        return result_with(req, [])

    clock = Clock()
    deps = make_deps(tmp_path, clock, pods=FakePods({"cartservice-abc-1#0"}))
    record, _, _, _ = run(tmp_path, "full", FakeBrainClient(respond), deps=deps, clock=clock)
    assert frozen_at_call == [frozenset({"cartservice-abc-1"})]
    assert [e["pods"] for e in record.fault_events if e["kind"] == "frozen"] == [["cartservice-abc-1"]]


def test_bad_deploy_is_not_frozen(tmp_path: Path) -> None:
    from rcagent_runner.faults.deploy import BadDeployFault  # noqa: PLC0415

    class FakeWriter:
        def __init__(self) -> None:
            self.envs = {"EXTRA_LATENCY": None}
            self.patches: list[dict[str, str | None]] = []

        def env(self, deployment: str) -> dict[str, str | None]:
            return {k: v for k, v in self.envs.items() if v is not None}

        def revision(self, deployment: str) -> int:
            return 3

        def set_env(self, deployment: str, values: dict[str, str | None]) -> int:
            self.patches.append(dict(values))
            self.envs.update(values)
            return 4

    sc = Scenario(
        id="bad_deploy-productcatalogservice",
        fault_type="bad_deploy",
        target="productcatalogservice",
        params={"env": {"EXTRA_LATENCY": "800ms"}},
    )
    writer = FakeWriter()
    fault = BadDeployFault(sc, type("Ctx", (), {"writer": writer})())  # type: ignore[arg-type]

    acts = [
        action("act-1", "rollback_deployment", "productcatalogservice"),  # removed the fault itself
        action("act-2", "rollback_deployment", "cartservice"),  # wrong target: left applied
    ]

    def agent_rollback(req: RemediateRequest) -> RemediateResult:
        writer.envs["EXTRA_LATENCY"] = None  # the agent's rollback_deployment restored the template
        return result_with(req, acts)

    undo = FakeActuator(acts)
    clock = Clock()
    deps = make_deps(tmp_path, clock, actuator=undo)
    record, _, _, _ = run(
        tmp_path, "full", FakeBrainClient(agent_rollback), deps=deps, fault=fault, scenario=sc
    )
    assert not any(e["kind"] == "frozen" for e in record.fault_events)
    assert undo.calls == ["act-2"]  # only the rollback of another service is undone
    assert writer.patches == [{"EXTRA_LATENCY": "800ms"}]  # cleanup found the env restored: no patch
    assert record.cleanup is not None
    assert any("already restored" in n for n in record.cleanup.notes)


def test_cleanup_undoes_what_the_actuator_lists_as_still_applied(tmp_path: Path) -> None:
    acts = [
        action("act-1", "restart_pod"),  # no undo
        action("act-2", "rollback_deployment"),  # cpu_stress: a rollback of the target is left applied
        action("act-3", "scale_up", state="rolled_back"),  # the brain already rolled it back
        action("act-4", "traffic_limit", dry_run=True),  # never applied
        action("act-5", "scale_up"),
        action("act-6", "traffic_limit"),
        action("act-7", "scale_up", state="failed"),  # failure after a write: undo recorded
        action("act-8", "scale_up", state="failed", undo=False),  # invalid: nothing written
    ]
    # the brain's result lists none of them (e.g. it lost track): the actuator's list decides
    actuator = FakeActuator(acts, fail={"act-6"})
    clock = Clock()
    deps = make_deps(tmp_path, clock, actuator=actuator)
    record, deps, _, _ = run(tmp_path, "full", FakeBrainClient(lambda req: result_with(req, [])), deps=deps)
    assert actuator.calls == ["act-7", "act-6", "act-5", "act-2"]  # latest first
    undone = {u["action_id"]: u for u in record.cleanup.undone_actions}  # type: ignore[union-attr]
    assert undone["act-5"]["restored"] is True and undone["act-5"]["error"] is None
    assert undone["act-6"]["restored"] is False and "actuator down" in undone["act-6"]["error"]
    assert record.rollbacks == []
    # the failed undo stays on record: the next preflight refuses, the matrix halts
    (left,) = deps.active.all()
    assert left.run_id == record.run_id and left.leftover_actions == ["act-6"] and left.chaos_kind is None
    assert any("act-6" in p for p in cleanup_problems(record))
    with pytest.raises(PreflightError, match="leftover actions"):
        run(tmp_path, "full", FakeBrainClient(scale_up_recovered), deps=deps, seq=2)


def test_unhealthy_cleanup_drops_the_cached_baseline(tmp_path: Path) -> None:
    cache = BaselineCache()
    clock = Clock()
    deps = make_deps(tmp_path, clock, health_fn=lambda b, base, cfg: HealthResult(False, 300.0, []))
    record, _, _, _ = run(tmp_path, "a", None, deps=deps, baseline_cache=cache)
    assert cache.value is None and cleanup_problems(record) == [
        "stand did not return to baseline (health check)"
    ]
    healthy = make_deps(tmp_path, clock)
    run(tmp_path, "a", None, deps=healthy, baseline_cache=cache, seq=2)
    assert cache.value is not None


def test_preflight_integrity_refuses_without_injecting(tmp_path: Path) -> None:
    fault = FakeFault()
    deps = make_deps(tmp_path, Clock(), integrity=lambda: ["deployment cartservice: replicas 2 != golden 1"])
    with pytest.raises(PreflightError, match="replicas 2 != golden 1"):
        run(tmp_path, "full", FakeBrainClient(scale_up_recovered), deps=deps, fault=fault)
    assert fault.last_ground_truth is None and list(deps.store.iter_records("unit")) == []


def test_run_ids_never_collide(tmp_path: Path) -> None:
    clock = Clock()
    deps = make_deps(tmp_path, clock)
    first, _, _, _ = run(tmp_path, "a", None, deps=deps, clock=clock)
    clock.t = T0  # same second again
    second, _, _, _ = run(tmp_path, "a", None, deps=deps, clock=clock)
    assert second.run_id == f"{first.run_id}-2"
    with pytest.raises(PreflightError, match="already has a record"):
        run(tmp_path, "a", None, deps=deps, run_id=first.run_id)


def test_brain_failure_keeps_the_actuators_actions(tmp_path: Path) -> None:
    acts = [action("act-1", "scale_up")]
    partial = {"stage": "verifying", "result": {"slo_checks": [], "policy_checks": [], "actions": []}}

    def timeout(req: RemediateRequest) -> RemediateResult:
        raise BrainError("brain run not done within 1920 s", partial)

    actuator = FakeActuator(acts)
    deps = make_deps(tmp_path, Clock(), actuator=actuator)
    record, _, _, _ = run(tmp_path, "full", FakeBrainClient(timeout), deps=deps)
    assert record.outcome.status == "error" and "1920" in (record.outcome.reason or "")
    assert [a.action_id for a in record.actions] == ["act-1"]
    assert any("actuator's audit list" in n for n in record.notes)
    assert actuator.calls == ["act-1"]  # and the stand was restored
    assert "t_remediation_end" in record.timings


def test_unreadable_actuator_list_falls_back_and_counts_as_failed(tmp_path: Path) -> None:
    actuator = FakeActuator(list_error=True)
    deps = make_deps(tmp_path, Clock(), actuator=actuator)
    brain = FakeBrainClient(lambda req: result_with(req, [action("act-1", "scale_up")]))
    record, _, _, _ = run(tmp_path, "full", brain, deps=deps)
    assert actuator.calls == ["act-1"]  # the brain's actions were undone instead
    assert any("unreadable" in p for p in cleanup_problems(record))


def test_detector_timeout_skips_the_brain(tmp_path: Path) -> None:
    brain = FakeBrainClient(scale_up_recovered)
    clock = Clock()
    deps = make_deps(tmp_path, clock, detector_factory=TimeoutDetector)
    record, _, _, _ = run(tmp_path, "full", brain, deps=deps)
    assert brain.requests == []
    assert record.outcome.status == "completed" and record.outcome.recovered is False
    assert record.llm is not None and record.mode == "auto"


def test_brain_failure_is_an_error_record_and_cleanup_runs(tmp_path: Path) -> None:
    def boom(req: RemediateRequest) -> RemediateResult:
        raise RuntimeError("brain exploded")

    record, deps, fault, _ = run(tmp_path, "full", FakeBrainClient(boom))
    assert record.outcome.status == "error" and "brain exploded" in (record.outcome.reason or "")
    assert fault.cleaned and deps.active.all() == []
    assert deps.store.exists("unit", record.run_id)


def test_aborted_outcome_is_recorded(tmp_path: Path) -> None:
    aborted = Outcome(status="aborted", escalated=True, escalation_reason="budget")
    record, _, _, _ = run(tmp_path, "full", FakeBrainClient(lambda req: result_with(req, outcome=aborted)))
    assert record.outcome.status == "aborted" and record.outcome.escalation_reason == "budget"


def test_progress_events_and_given_run_id(tmp_path: Path) -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    def progress(stage: str, detail: dict[str, Any]) -> None:
        events.append((stage, detail))
        if stage == "ranked":
            raise RuntimeError("sink down")  # never fails the run

    record, _, _, _ = run(
        tmp_path, "full", FakeBrainClient(scale_up_recovered), run_id="ui-run-1", progress=progress
    )
    assert record.run_id == "ui-run-1"
    stages = [s for s, _ in events]
    assert stages == [
        "baseline",
        "injected",
        "detecting",
        "detected",
        "ranked",
        "remediating",
        "cleanup",
        "record_written",
    ]
    assert events[-1][1]["path"].endswith("ui-run-1.json")


def test_failed_is_emitted_last_after_the_record(tmp_path: Path) -> None:
    events: list[str] = []
    aborted = Outcome(status="aborted", escalated=True, escalation_reason="kill_switch")
    run(
        tmp_path,
        "full",
        FakeBrainClient(lambda req: result_with(req, outcome=aborted)),
        progress=lambda stage, detail: events.append(stage),
    )
    assert events[-3:] == ["cleanup", "record_written", "failed"]


def test_run_without_brain_is_refused_for_remediating_configurations(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="needs a brain"):
        run(tmp_path, "full", None)


def test_golden_snapshot_is_required_beyond_configuration_a(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, Clock(), golden_present=lambda: False)
    with pytest.raises(PreflightError, match="no golden snapshot: run runner golden-snapshot"):
        run(tmp_path, "full", FakeBrainClient(scale_up_recovered), deps=deps)
    record, _, _, _ = run(tmp_path, "a", None, deps=deps)  # (a) changes nothing: allowed
    assert record.outcome.status == "completed"


def test_interrupt_writes_an_aborted_record_then_reraises(tmp_path: Path) -> None:
    def interrupted(req: RemediateRequest) -> RemediateResult:
        raise KeyboardInterrupt("signal 15")

    actuator = FakeActuator([action("act-1", "scale_up")])
    deps = make_deps(tmp_path, Clock(), actuator=actuator)
    fault = FakeFault()
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, "full", FakeBrainClient(interrupted), deps=deps, fault=fault)
    (record,) = list(deps.store.iter_records("unit"))
    assert record.outcome.status == "aborted" and record.outcome.reason == "interrupted"
    assert [a.action_id for a in record.actions] == ["act-1"]  # partial data from the actuator
    assert record.ranking is not None and "t_frozen" in record.timings
    assert fault.cleaned and actuator.calls == ["act-1"] and deps.active.all() == []


def test_hung_keeper_is_a_cleanup_problem(tmp_path: Path) -> None:
    record, _, _, _ = run(tmp_path, "a", None)
    record.fault_events.append({"kind": "error", "error": "stop: check still running"})
    assert "fault keeper did not stop (a re-injection hung)" in cleanup_problems(record)


def test_clean_gap_and_window_clamp(tmp_path: Path) -> None:
    """Smoke 06.10.2026: the previous incident must neither precede the injection by < 5 min nor
    fall into the detector / localizer history."""
    from rcagent_runner.testing import BASELINE, FakeBuilder, FakeDetector  # noqa: PLC0415

    clock = Clock(T0 - timedelta(seconds=60))
    cache = BaselineCache()
    cache.value = BASELINE.model_copy(update={"t_to": clock.t})  # reused: no fresh measurement
    cache.dirty_until = T0 - timedelta(seconds=60)  # previous cleanup ended 60 s ago
    builder = FakeBuilder()
    deps = make_deps(tmp_path, clock, builder=builder)
    FakeDetector.instances.clear()
    record, _, _, _ = run(
        tmp_path, "full", FakeBrainClient(scale_up_recovered), deps=deps, clock=clock, baseline_cache=cache
    )
    # the cached baseline predates the cleanup: re-measured over [cleanup + 30 s, + 5 min]
    clean = T0 - timedelta(seconds=30)
    assert any("re-measured" in n for n in record.notes)
    assert record.timings["t_baseline_from"] == clean
    assert record.timings["t_baseline_to"] == clean + timedelta(minutes=5)
    assert record.timings["t_clean_since"] == clean
    assert FakeDetector.instances[-1].history_start == clean
    (start, _end) = builder.builds[-1]
    assert start == clean  # clamped, not t_detect - 15 min
    assert record.config_snapshot["run"]["clean_gap_s"] == 300


def test_health_checks_wait_for_settled_rollouts(tmp_path: Path) -> None:
    order: list[str] = []

    def settled(name: str) -> int:
        order.append(f"settled:{name}")
        if name == "frontend-proxy":
            raise RuntimeError("still terminating")
        return 3

    def health(b: Any, base: Any, cfg: Any) -> HealthResult:
        order.append("health")
        return HealthResult(True, 60.0, [])

    acts = [action("act-1", "traffic_limit", target="frontend"), action("act-2", "scale_up")]
    deps = make_deps(tmp_path, Clock(), actuator=FakeActuator(acts), wait_settled=settled, health_fn=health)
    record, _, _, _ = run(tmp_path, "full", FakeBrainClient(lambda req: result_with(req, acts)), deps=deps)
    assert order == [
        "settled:cartservice",
        "settled:frontend",
        "settled:frontend-proxy",
        "health",
    ]
    assert any(p.startswith("rollout not settled: frontend-proxy") for p in cleanup_problems(record))


def test_detector_history_is_clamped_to_the_clean_period() -> None:
    from rcagent_core.detector import Detector, DetectorConfig  # noqa: PLC0415
    from rcagent_runner.testing import BASELINE  # noqa: PLC0415

    starts: list[Any] = []

    class Spy:
        slo_window = "2m"

        def build(self, start: Any, end: Any, step_s: int = 15) -> Any:
            starts.append(start)
            raise RuntimeError("stop here")

    det = Detector(Spy(), DetectorConfig(), BASELINE)  # type: ignore[arg-type]
    now = T0 + timedelta(minutes=30)
    with pytest.raises(RuntimeError):
        det.evaluate_once(now)
    det.history_start = now - timedelta(minutes=6)
    with pytest.raises(RuntimeError):
        det.evaluate_once(now)
    assert starts == [now - timedelta(minutes=DetectorConfig().window_minutes), now - timedelta(minutes=6)]


def test_clean_since_survives_a_new_process(tmp_path: Path) -> None:
    """A separate invocation (fresh cache, fresh deps) still waits for the clean gap after the
    previous process's cleanup, read from the state registry."""
    from rcagent_runner.state import ActiveFaultStore  # noqa: PLC0415

    clock = Clock()
    first, _, _, _ = run(tmp_path, "a", None, deps=make_deps(tmp_path, clock), clock=clock)
    store = ActiveFaultStore(tmp_path)
    last = store.last_cleanup()
    assert last is not None and last.healthy and last.run_id == first.run_id
    assert first.cleanup is not None and last.t_end == first.cleanup.t_end
    assert store.all() == []  # the state file is never read as an active fault

    clock2 = Clock(last.t_end + timedelta(seconds=30))  # "new process" 30 s later, nothing in memory
    second, _, _, _ = run(tmp_path, "a", None, deps=make_deps(tmp_path, clock2), clock=clock2, seq=2)
    # the baseline window starts after the persisted cleanup end + 30 s settle
    assert second.timings["t_baseline_from"] == last.t_end + timedelta(seconds=30)
    assert second.timings["t_clean_since"] == last.t_end + timedelta(seconds=30)
    # never goes backwards
    store.save_last_cleanup(last.t_end - timedelta(hours=1), healthy=False)
    assert store.last_cleanup().t_end >= last.t_end  # type: ignore[union-attr]


def test_smoke2_baseline_never_overlaps_the_previous_verification_tail(tmp_path: Path) -> None:
    """smoke2 06.10.2026: cleanup ended 20:19:59, the next baseline window was 20:17:48-20:22:48
    (frontend p99 8314.7 ms). Now: the window starts >= 20:20:29, and an implausible value is
    re-measured, then refused."""
    from datetime import datetime  # noqa: PLC0415

    from rcagent_runner.state import ActiveFaultStore  # noqa: PLC0415
    from rcagent_runner.testing import BASELINE  # noqa: PLC0415

    utc = T0.tzinfo
    cleanup_end = datetime(2026, 10, 6, 20, 19, 59, tzinfo=utc)
    ActiveFaultStore(tmp_path).save_last_cleanup(cleanup_end, healthy=True, run_id="previous")
    clock = Clock(datetime(2026, 10, 6, 20, 22, 48, tzinfo=utc))
    values = iter([8314.7, 31.0])

    def measure(b: Any, m: int) -> Any:
        now = clock.now()
        p99 = {"frontend": next(values)}
        return BASELINE.model_copy(
            update={"t_from": now - timedelta(minutes=m), "t_to": now, "p99_ms": p99}
        ), []

    deps = make_deps(tmp_path, clock, baseline_fn=measure, baseline_p99_limit_ms=200.0)
    record, _, _, _ = run(tmp_path, "a", None, deps=deps, clock=clock)
    assert record.timings["t_baseline_from"] >= cleanup_end + timedelta(seconds=30)
    assert record.baseline is not None and record.baseline.p99_ms["frontend"] == 31.0
    assert any("rejected: frontend p99 8314.7 ms > plausible max 200 ms" in n for n in record.notes)

    always_bad = make_deps(
        tmp_path, Clock(datetime(2026, 10, 7, 9, 0, tzinfo=utc)), baseline_p99_limit_ms=50.0
    )  # the fake measures 100 ms: never plausible
    with pytest.raises(PreflightError, match="baseline rejected: no plausible baseline after 6 attempts"):
        run(tmp_path, "full", FakeBrainClient(scale_up_recovered), deps=always_bad, seq=2)


def test_baseline_limit_and_spike_rule(tmp_path: Path) -> None:
    import json  # noqa: PLC0415

    from rcagent_runner.baseline import assess_stability, baseline_p99_limit  # noqa: PLC0415

    assert baseline_p99_limit(tmp_path) == (200.0, "experiment.yaml baseline_frontend_p99_max_ms")
    (tmp_path / "detector-calibration-20261006T152420Z.json").write_text(
        json.dumps({"baseline_p99_ms": 27.8})
    )
    assert baseline_p99_limit(tmp_path)[0] == 55.6  # min(2 x 27.8, 200) (ADR-027)
    assert baseline_p99_limit(tmp_path, 200.0, 3.0)[0] == pytest.approx(83.4)
    # the stand's newest calibration (adr020-45s sorts after the dated names): 2 x 28.5125 ≈ 57 ms
    (tmp_path / "detector-calibration-adr020-45s-20261007T075446Z.json").write_text(
        json.dumps({"baseline_p99_ms": 28.5125})
    )
    limit, source = baseline_p99_limit(tmp_path)
    assert limit == pytest.approx(57.025) and "adr020-45s" in source
    assert limit < 70.0  # smoke3 run d's 70 ms baseline is now re-measured
    (tmp_path / "detector-calibration-zz-20261007T090000Z.json").write_text(
        json.dumps({"baseline_p99_ms": 150.0})
    )
    limit, source = baseline_p99_limit(tmp_path)
    assert limit == 200.0 and source.startswith("cap")  # 2 x 150 > the absolute cap
    calm = [30.0] * 19 + [9634.0]  # one sample of the previous incident's tail
    st = assess_stability(calm)
    assert not st.stable and st.reason.startswith("spike 9634 ms")
    assert assess_stability([30.0] * 19 + [250.0]).stable  # 8x median: healthy noise


def test_smoke3_first_baseline_after_cleanup_is_not_rejected_by_rounding(tmp_path: Path) -> None:
    """smoke3 07.10.2026: cleanup ended 08:09:41.266804 → clean period from 08:10:11.266804; the
    window (whole seconds) started 08:10:11 and attempt 1 was rejected. Now the allowed start is
    rounded up to 08:10:12 and the first attempt is accepted (ADR-027)."""
    from datetime import datetime  # noqa: PLC0415

    from rcagent_runner.incident import ceil_second  # noqa: PLC0415
    from rcagent_runner.state import ActiveFaultStore  # noqa: PLC0415
    from rcagent_runner.testing import BASELINE  # noqa: PLC0415

    utc = T0.tzinfo
    cleanup_end = datetime(2026, 10, 7, 8, 9, 41, 266804, tzinfo=utc)
    assert ceil_second(cleanup_end + timedelta(seconds=30)) == datetime(2026, 10, 7, 8, 10, 12, tzinfo=utc)
    assert ceil_second(datetime(2026, 10, 7, 8, 10, 12, tzinfo=utc)) == datetime(
        2026, 10, 7, 8, 10, 12, tzinfo=utc
    )
    ActiveFaultStore(tmp_path).save_last_cleanup(cleanup_end, healthy=True, run_id="previous")
    clock = Clock(datetime(2026, 10, 7, 8, 10, 16, 500000, tzinfo=utc))
    attempts: list[datetime] = []

    def measure(b: Any, m: int) -> Any:  # as measure_baseline: the window end drops microseconds
        end = clock.now().replace(microsecond=0)
        attempts.append(end)
        return BASELINE.model_copy(update={"t_from": end - timedelta(minutes=m), "t_to": end}), []

    deps = make_deps(tmp_path, clock, baseline_fn=measure, baseline_p99_limit_ms=200.0)
    record, _, _, _ = run(tmp_path, "a", None, deps=deps, clock=clock)
    assert len(attempts) == 1  # accepted on the first attempt
    assert record.timings["t_baseline_from"] == datetime(2026, 10, 7, 8, 10, 12, tzinfo=utc)
    assert not any("rejected" in n for n in record.notes)


def test_cleanup_health_needs_five_consecutive_checks() -> None:
    """ADR-027: 5 consecutive healthy checks after the rollout settle (was 3)."""
    from rcagent_runner.baseline import HealthConfig  # noqa: PLC0415

    assert HealthConfig().checks == 5
    cfg = ExperimentConfig.load_yaml(Path(__file__).resolve().parents[3] / "configs" / "experiment.yaml")
    assert cfg.health.checks == 5 and cfg.baseline_frontend_max_factor == 2.0
    assert cfg.baseline_frontend_p99_max_ms == 200.0
