"""Command-line entry point of the experiment runner.

Commands: version, scenarios, status, baseline, inject, cleanup, check-adr007, check-adr011 (Stage 2);
run / matrix / export / rerank / calibrate-detector; llm-check (Stage 3).

Stage 3 environment (besides `rcagent_core.settings.Settings`): `ACTUATOR_URL` (default
http://127.0.0.1:8011) and `ACTUATOR_TOKEN` (the in-process brain's actions and the cleanup undo of
actions left applied), `BRAIN_DB` (in-process stage store; default `<app>/.dev/runner-brain.db`),
`BRAIN_URL` / `BRAIN_TOKEN` (`--brain http`, required for mode human-approve), the LLM keys
(`ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`; never printed).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import signal
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

import typer
import yaml
from kubernetes import client as k8s_client

from rcagent_brain.actuator_client import ActuatorClient
from rcagent_brain.deps import DEFAULT_ACTUATOR_URL, build_deps
from rcagent_brain.stages import StageStore
from rcagent_core import __version__ as core_version
from rcagent_core.agent.prompts import PROMPTS_VERSION, load_prompts
from rcagent_core.detector import Detector, DetectorConfig, SloGate
from rcagent_core.features import FeatureMatrixBuilder
from rcagent_core.llm.base import (
    LLMError,
    LLMsFile,
    LLMUnavailable,
    Message,
    default_llms_path,
    load_llms,
    make_adapter,
    reply_cost_usd,
)
from rcagent_core.llm.budget import Budget
from rcagent_core.localizer import BaroLocalizer
from rcagent_core.logging import configure_logging, get_logger
from rcagent_core.policy import PolicyConfig, default_policy_path
from rcagent_core.schemas import GroundTruth, IncidentRecord, Scenario, remediation_metrics_for
from rcagent_core.settings import Settings
from rcagent_core.stats import N_BOOT
from rcagent_core.store import RunStore
from rcagent_core.telemetry.jaeger import JaegerClient
from rcagent_core.telemetry.k8s import K8sReader
from rcagent_core.telemetry.prometheus import PrometheusClient
from rcagent_runner.actuator import (
    ActuatorError,
    ActuatorOps,
    RunnerActuator,
    actuator_ready_problems,
    undo_candidates,
)
from rcagent_runner.baseline import (
    HealthConfig,
    baseline_p99_limit,
    measure_baseline,
    measure_stable_baseline,
    wait_healthy,
)
from rcagent_runner.brain_client import BrainClient, HttpBrain, InProcessBrain, default_store_path
from rcagent_runner.chaos import ChaosClient
from rcagent_runner.export import write_export
from rcagent_runner.faults import FaultContext, build_fault
from rcagent_runner.faults.deploy import BadDeployFault
from rcagent_runner.incident import (
    NO_GOLDEN,
    BaselineCache,
    ExperimentConfig,
    IncidentDeps,
    PreflightError,
    cleanup_problems,
    code_version,
    config_digest,
    run_config_snapshot,
    run_incident,
)
from rcagent_runner.integrity import (
    PROXY_CONFIGMAP,
    PROXY_RPS_KEY,
    PROXY_UNLIMITED,
    check_integrity,
    golden_path,
    load_golden,
)
from rcagent_runner.k8s_rw import K8sWriter
from rcagent_runner.lease import LeaseError, RunLease
from rcagent_runner.rerank import rerank_experiment
from rcagent_runner.runspec import (
    CONFIGURATIONS,
    PlanItem,
    expand_plan,
    record_key,
    record_llm,
    validate_run,
    variants,
)
from rcagent_runner.scenarios import by_id, load_scenarios
from rcagent_runner.state import ActiveFault, ActiveFaultStore, RunnerLock, RunnerLockedError
from rcagent_runner.stats_report import write_report as write_stats_report

app = typer.Typer(
    help="Experiment runner: fault injection, incident loop, matrix, export.", no_args_is_help=True
)
log = get_logger("runner")


@dataclass
class Runtime:
    settings: Settings
    prom: PrometheusClient
    jaeger: JaegerClient
    builder: FeatureMatrixBuilder
    reader: K8sReader
    chaos: ChaosClient
    writer: K8sWriter
    scenarios: list[Scenario]
    active: ActiveFaultStore

    @property
    def fault_ctx(self) -> FaultContext:
        return FaultContext(self.chaos, self.writer, self.reader, self.settings.boutique_namespace)


def runtime() -> Runtime:
    s = Settings()
    prom = PrometheusClient(s.prometheus_url, auth=s.prometheus_auth, timeout_s=15, retries=6)
    return Runtime(
        settings=s,
        prom=prom,
        jaeger=JaegerClient(s.jaeger_url, auth=s.prometheus_auth),
        builder=FeatureMatrixBuilder(prom, namespace=s.boutique_namespace),
        reader=K8sReader(s.kubeconfig_brain, s.boutique_namespace),
        chaos=ChaosClient(s.kubeconfig_runner, s.boutique_namespace),
        writer=K8sWriter(s.kubeconfig_runner, s.boutique_namespace),
        scenarios=load_scenarios(s.configs_dir / "scenarios.yaml"),
        active=ActiveFaultStore(s.results_dir),
    )


def _stand_dir(rt: Runtime) -> Path:
    d = rt.settings.results_dir / "raw" / "stand"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _now_tag() -> str:
    return f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}"


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=str)


@app.callback()
def main(verbose: bool = typer.Option(False, "--verbose", "-v", help="Human-readable logs")) -> None:
    """Experiment runner for the thesis stand."""
    configure_logging("INFO", json_output=not verbose)


@app.command()
def version() -> None:
    """Print package versions."""
    typer.echo(f"rcagent-core {core_version}")


@app.command()
def scenarios() -> None:
    """List scenario ids."""
    for sc in runtime().scenarios:
        typer.echo(f"{sc.id:40} {sc.fault_type:12} {sc.target}")


@app.command()
def status() -> None:
    """Active chaos objects, active faults on record, pods not ready, frontend SLO now."""
    rt = runtime()
    typer.echo(f"active chaos objects: {rt.chaos.list_active()}")
    typer.echo(f"active faults on record: {[a.run_id for a in rt.active.all()]}")
    leftovers = {a.run_id: a.leftover_actions for a in rt.active.all() if a.leftover_actions}
    if leftovers:
        typer.echo(f"leftover actions not undone: {leftovers}")
    typer.echo(f"stand integrity: {stand_integrity(rt) or 'ok'}")
    sample = ("frontend", "cartservice", "checkoutservice", "productcatalogservice")
    not_ready = [p.name for svc in sample for p in rt.reader.pods(svc) if not p.ready]
    typer.echo(f"pods not ready (sample): {not_ready}")
    now = datetime.now(UTC)
    slo = rt.builder.build_slo(now - timedelta(minutes=2), now).iloc[-1]
    typer.echo(
        f"frontend p99={slo['frontend_latency-99']:.1f} ms "
        f"err={slo['frontend_error']:.4f} rps={slo['frontend_rps']:.2f}"
    )


@app.command()
def baseline(minutes: int = 5) -> None:
    """Measure and print the healthy baseline."""
    rt = runtime()
    b, st = measure_baseline(rt.builder, minutes=minutes)
    typer.echo(b.model_dump_json(indent=2))
    typer.echo(f"stability: {st}")


@app.command()
def inject(scenario_id: str, run_id: str | None = None) -> None:
    """Inject a fault and leave it active (use `cleanup` to remove)."""
    rt = runtime()
    sc = by_id(rt.scenarios, scenario_id)
    run_id = run_id or f"manual-{_now_tag()}"
    fault = build_fault(sc, rt.fault_ctx)
    gt = fault.inject(run_id)
    state = ActiveFault(
        run_id=run_id, scenario=sc, t_inject=gt.t_inject, revision_before=gt.deployment_revision_before
    )
    if gt.chaos_object:
        state.chaos_kind, state.chaos_name = gt.chaos_object.split("/", 1)
    if isinstance(fault, BadDeployFault):
        state.previous_env = fault.previous
    rt.active.save(state)
    typer.echo(gt.model_dump_json(indent=2))


def undo_fault(rt: Runtime, state: ActiveFault, ops: ActuatorOps | None = None) -> list[str]:
    """Remove a fault on record and undo the actions its run left applied: the recorded leftovers and
    every undo candidate of the actuator's list for that run (an interrupted run never reached its own
    cleanup). Returns the action ids still not undone; the record entry is kept while any remain.
    An entry in phase "injecting" (the process died inside `fault.inject()`) is handled the same
    way: its chaos objects are found by the run label; a half-applied bad_deploy env patch without a
    recorded previous env is reported by the stand-integrity check (golden digest) instead."""
    if state.phase == "injecting":
        log.warning("cleanup_injecting_entry", run_id=state.run_id, fault_type=state.scenario.fault_type)
    rt.chaos.delete_run(state.run_id)  # every chaos object of the run, by label
    if state.chaos_kind and state.chaos_name:
        rt.chaos.delete(state.chaos_kind, state.chaos_name)
    if state.previous_env:
        rt.writer.set_env(state.scenario.target, dict(state.previous_env))
    ops = ops or runner_actuator()
    gt = GroundTruth(
        fault_type=state.scenario.fault_type, target=state.scenario.target, t_inject=state.t_inject
    )
    todo: dict[str, str] = {aid: "recorded leftover" for aid in state.leftover_actions}
    try:
        for a in undo_candidates(ops.list_actions(state.run_id), gt):
            todo.setdefault(a.action_id, f"{a.action} of {a.target}")
    except Exception as exc:
        log.warning("cleanup_actuator_list_failed", run_id=state.run_id, error=f"{type(exc).__name__}: {exc}")
        if not state.leftover_actions:
            todo["?"] = "actuator list unreadable"
    remaining: list[str] = []
    for aid, what in todo.items():
        if aid == "?":
            remaining.append(aid)
            continue
        try:
            rb = ops.rollback(aid)
            if not rb.restored:
                remaining.append(aid)
            log.info(
                "cleanup_action_undone", run_id=state.run_id, action_id=aid, what=what, restored=rb.restored
            )
        except Exception as exc:
            remaining.append(aid)
            log.warning(
                "cleanup_undo_failed",
                run_id=state.run_id,
                action_id=aid,
                error=f"{type(exc).__name__}: {exc}",
            )
    if remaining:
        state.chaos_kind = state.chaos_name = None
        state.previous_env = {}
        state.leftover_actions = [a for a in remaining if a != "?"]
        rt.active.save(state)
        log.warning("fault_cleanup_incomplete", run_id=state.run_id, remaining=remaining)
    else:
        rt.active.remove(state.run_id)
        log.info("fault_cleaned", run_id=state.run_id)
    return remaining


def stand_integrity(rt: Runtime) -> list[str]:
    """Problems of the stand against its golden state (`integrity.py`); empty = clean."""
    golden = load_golden(_stand_dir(rt))
    deployments = rt.writer.deployments_state()
    rps = rt.writer.configmap_value(PROXY_CONFIGMAP, PROXY_RPS_KEY)
    return check_integrity(deployments, rps, golden[1] if golden else None, rt.chaos.list_active())


def run_lease(rt: Runtime) -> RunLease:
    """The cluster run lease (ConfigMap rcagent-run-lease, runner-rw)."""
    return RunLease(rt.writer.core, rt.settings.boutique_namespace)


def _foreign_lease_or_exit(rt: Runtime, force: bool, what: str) -> set[str]:
    """Refuse (exit 2) while another runner holds a valid run lease, unless `force` (loud warning).
    Returns the chaos run labels to leave alone (none when forced)."""
    lease = run_lease(rt)
    try:
        held = lease.foreign()
    except LeaseError as exc:
        if not force:
            typer.echo(f"REFUSED: {what}: run lease unreadable ({exc}); --force to proceed anyway")
            raise typer.Exit(code=2) from None
        held = None
    if held is not None and not force:
        typer.echo(
            f"REFUSED: {what}: another runner holds the run lease ({held.holder_id}); it would remove "
            "that incident's fault. Stop it first, or --force (destroys its run)."
        )
        raise typer.Exit(code=2)
    if force:
        typer.echo(
            "WARNING: --force: ignoring the run lease"
            + (f" held by {held.holder_id}: ITS INCIDENT WILL BE DISRUPTED" if held is not None else "")
        )
        return set()
    return lease.protected_run_labels()


@app.command()
def cleanup(
    all_chaos: bool = typer.Option(False, "--all", help="Also delete chaos objects not on record"),
    force: bool = typer.Option(False, "--force", help="Ignore another runner's valid run lease (dangerous)"),
) -> None:
    """Undo active faults (chaos objects, env patches) and leftover agent actions on record.
    Refused (exit 2) while another runner holds a valid run lease (`lease.py`), unless --force."""
    rt = runtime()
    keep = _foreign_lease_or_exit(rt, force, "cleanup")
    remaining = {state.run_id: undo_fault(rt, state) for state in rt.active.all()}
    if all_chaos:
        typer.echo(f"deleted {rt.chaos.cleanup_all(keep_run_labels=keep)} chaos objects")
    typer.echo(f"active chaos objects now: {rt.chaos.list_active()}")
    left = {k: v for k, v in remaining.items() if v}
    problems = stand_integrity(rt)
    typer.echo(f"stand integrity: {problems or 'ok'}")
    if left:
        typer.echo(f"NOT undone (still on record): {left}")
        raise typer.Exit(code=1)


@app.command("golden-snapshot")
def golden_snapshot() -> None:
    """Record the stand's golden state (replicas, pod-template digests, proxy rate limit) into
    results/raw/stand/golden-<stamp>.json. Take it on a clean, healthy stand only."""
    rt = runtime()
    if rt.active.all():
        raise typer.BadParameter("active faults on record: run `runner cleanup` first")
    rps = rt.writer.configmap_value(PROXY_CONFIGMAP, PROXY_RPS_KEY)
    if rps != PROXY_UNLIMITED:
        raise typer.BadParameter(f"{PROXY_CONFIGMAP} {PROXY_RPS_KEY}={rps!r}: a traffic limit is applied")
    snap: dict[str, Any] = {
        "t": datetime.now(UTC).isoformat(),
        "namespace": rt.settings.boutique_namespace,
        "deployments": rt.writer.deployments_state(),
        "proxy_rate_limit_rps": rps,
    }
    not_one = {k: v["replicas"] for k, v in snap["deployments"].items() if v["replicas"] != 1}
    out = golden_path(_stand_dir(rt), _now_tag())
    out.write_text(_dump(snap))
    typer.echo(f"written {out} ({len(snap['deployments'])} deployments; replicas != 1: {not_one or 'none'})")


# ---------------------------------------------------------------- ADR checks


def _cpu_ratio(rt: Runtime, service: str, seconds: int) -> float:
    end = datetime.now(UTC)
    m = rt.builder.build(end - timedelta(seconds=seconds), end)
    return float(m[f"{service}_cpu"].mean())


@app.command("check-adr007")
def check_adr007(target: str = "cartservice", sample_s: int = 60) -> None:
    """Does a CPU StressChaos follow the target pod after the pod is restarted? (ADR-007)"""
    rt = runtime()
    sc = by_id(rt.scenarios, f"cpu_stress-{target}")
    fault = build_fault(sc, rt.fault_ctx)
    run_id = f"adr007-{_now_tag()}"
    result: dict[str, Any] = {"target": target, "run_id": run_id, "t": datetime.now(UTC).isoformat()}
    result["cpu_before"] = _cpu_ratio(rt, target, sample_s)
    gt = fault.inject(run_id)
    kind, name = (gt.chaos_object or "/").split("/", 1)
    rt.active.save(
        ActiveFault(run_id=run_id, scenario=sc, t_inject=gt.t_inject, chaos_kind=kind, chaos_name=name)
    )
    try:
        time.sleep(sample_s)
        result["cpu_during"] = _cpu_ratio(rt, target, sample_s)
        result["records_before_restart"] = rt.chaos.container_records(kind, name)
        pods_before = [p.name for p in rt.reader.pods(target)]
        result["pods_before_restart"] = pods_before
        # Restart the pod the way the actuator will: delete it and let the Deployment recreate it.
        admin = K8sWriter(rt.settings.kubeconfig_admin, rt.settings.boutique_namespace)
        core = k8s_client.CoreV1Api(admin.apps.api_client)
        for pod in pods_before:
            core.delete_namespaced_pod(pod, rt.settings.boutique_namespace)
        admin.wait_rollout(target)
        time.sleep(30)
        result["pods_after_restart"] = [p.name for p in rt.reader.pods(target)]
        time.sleep(sample_s)
        result["cpu_after_restart"] = _cpu_ratio(rt, target, sample_s)
        result["records_after_restart"] = rt.chaos.container_records(kind, name)
        result["conditions_after_restart"] = rt.chaos.conditions(kind, name)
        before, during, after = result["cpu_before"], result["cpu_during"], result["cpu_after_restart"]
        result["persisted_after_restart"] = after > before + 0.5 * (during - before)
    finally:
        fault.cleanup()
        rt.active.remove(run_id)
    out = _stand_dir(rt) / f"adr007-{_now_tag()}.json"
    out.write_text(_dump(result))
    typer.echo(_dump(result))
    typer.echo(f"written {out}")


@app.command("check-adr011")
def check_adr011(sample_s: int = 120) -> None:
    """Do the bad_deploy env patches pass readiness yet break the frontend SLO? (ADR-011)"""
    rt = runtime()
    results: list[dict[str, Any]] = []
    base, _ = measure_stable_baseline(rt.builder, minutes=3)
    for sc in [s for s in rt.scenarios if s.fault_type == "bad_deploy"]:
        fault = build_fault(sc, rt.fault_ctx)
        if not isinstance(fault, BadDeployFault):
            raise TypeError(sc.id)
        run_id = f"adr011-{_now_tag()}"
        row: dict[str, Any] = {"scenario": sc.id, "run_id": run_id}
        gt = fault.inject(run_id)
        rt.active.save(
            ActiveFault(
                run_id=run_id,
                scenario=sc,
                t_inject=gt.t_inject,
                previous_env=fault.previous,
                revision_before=gt.deployment_revision_before,
            )
        )
        try:
            row["revision_before"] = gt.deployment_revision_before
            row["revision_after"] = gt.params.get("revision_after")
            time.sleep(sample_s)
            now = datetime.now(UTC)
            slo = rt.builder.build_slo(now - timedelta(seconds=sample_s), now)
            row["frontend_p99_base_ms"] = base.p99_ms["frontend"]
            row["frontend_p99_during_ms"] = float(slo["frontend_latency-99"].median())
            row["frontend_error_during"] = float(slo["frontend_error"].mean())
            row["pods_ready"] = all(p.ready for p in rt.reader.pods(sc.target))
            row["slo_breached"] = (
                row["frontend_p99_during_ms"] > 1.2 * row["frontend_p99_base_ms"]
                or row["frontend_error_during"] >= 0.01
            )
        finally:
            fault.cleanup()
            rt.active.remove(run_id)
            health = wait_healthy(rt.builder, base, HealthConfig())
            row["recovered_after_cleanup_s"] = health.elapsed_s if health.healthy else None
        results.append(row)
        typer.echo(_dump(row))
    out = _stand_dir(rt) / f"adr011-{_now_tag()}.json"
    out.write_text(_dump(results))
    typer.echo(f"written {out}")


# ---------------------------------------------------------------- incidents

PLACEHOLDER_MODEL = "PLACEHOLDER"


def _llms(rt: Runtime) -> LLMsFile:
    return load_llms(default_llms_path(rt.settings.configs_dir))


def actuator_client() -> ActuatorClient:
    """The brain's actuator client (in-process brain actions). Token from `ACTUATOR_TOKEN`."""
    token = os.environ.get("ACTUATOR_TOKEN") or None
    if token is None:
        log.warning("actuator_token_missing", detail="the actuator will answer 401")
    return ActuatorClient(os.environ.get("ACTUATOR_URL") or DEFAULT_ACTUATOR_URL, token)


def runner_actuator() -> RunnerActuator:
    """The runner's actuator view (audit list + cleanup undo); `ACTUATOR_URL`, `ACTUATOR_TOKEN`."""
    return RunnerActuator()


def incident_deps(rt: Runtime) -> IncidentDeps:
    detector_cfg = DetectorConfig.load(rt.settings.configs_dir / "detector.yaml")
    rt.builder.slo_window = detector_cfg.slo.rate_window  # SLO smoothing for detector and health checks
    experiment_cfg = ExperimentConfig.load_yaml(rt.settings.configs_dir / "experiment.yaml")
    snapshot = {
        "detector": json.loads(
            (rt.settings.configs_dir / "detector.yaml").read_text() and detector_cfg.model_dump_json()
        ),
        "experiment": yaml.safe_load((rt.settings.configs_dir / "experiment.yaml").read_text()),
        "scenarios_file": "configs/scenarios.yaml",
    }
    p99_limit, p99_source = baseline_p99_limit(
        _stand_dir(rt),
        experiment_cfg.baseline_frontend_p99_max_ms,
        experiment_cfg.baseline_frontend_max_factor,
    )
    log.info("baseline_p99_limit", limit_ms=round(p99_limit, 1), source=p99_source)
    policy = PolicyConfig.load(default_policy_path(rt.settings.configs_dir))
    llms = _llms(rt)
    golden = load_golden(_stand_dir(rt))
    snapshot.update(
        {
            "golden": (
                {"file": golden[0].name, "sha256": hashlib.sha256(golden[0].read_bytes()).hexdigest()}
                if golden is not None
                else None
            ),
            "baseline_p99_limit": {"limit_ms": round(p99_limit, 3), "source": p99_source},
            "llm_budget": {"caps": llms.caps.model_dump(mode="json"), "prices_date": str(llms.prices_date)},
            "prompts": {"version": PROMPTS_VERSION, "digest": load_prompts().digest()},
            "policy_digest": policy.digest(),
        }
    )
    return IncidentDeps(
        builder=rt.builder,
        pods=rt.reader,
        baseline_p99_limit_ms=p99_limit,
        localizer=BaroLocalizer(),
        store=RunStore(rt.settings.results_dir),
        active=rt.active,
        detector_cfg=detector_cfg,
        experiment_cfg=experiment_cfg,
        config_snapshot=snapshot,
        restart_target=rt.writer.rollout_restart,
        wait_settled=rt.writer.wait_settled,
        revisions=rt.writer.revisions,
        actuator=runner_actuator(),
        integrity=lambda: stand_integrity(rt),
        golden_present=lambda: load_golden(_stand_dir(rt)) is not None,
        policy=policy,
        llms=llms,
        lease=run_lease(rt),
    )


def brain_store_path(settings: Settings) -> str:
    """The in-process brain's stage store: `RUNNER_BRAIN_DB`, else `BRAIN_DB` (compose sets it for
    runner-api), else `<app>/.dev/runner-brain.db` — never the HTTP brain's database."""
    return (
        os.environ.get("RUNNER_BRAIN_DB")
        or os.environ.get("BRAIN_DB")
        or str(default_store_path(settings.configs_dir.resolve().parent))
    )


def make_brain(rt: Runtime, kind: str) -> BrainClient:
    """`inprocess`: the orchestrator in this process (brain-ro kubeconfig, the runner's telemetry
    clients and its SLO builder with the detector's 2 m rate window); `http`: the brain service."""
    if kind == "http":
        return HttpBrain(os.environ.get("BRAIN_URL", "http://127.0.0.1:8012"), os.environ.get("BRAIN_TOKEN"))
    if kind != "inprocess":
        raise typer.BadParameter(f"--brain must be inprocess or http, not {kind!r}")
    act = actuator_client()

    def factory(store: StageStore) -> Any:
        deps = build_deps(
            settings=rt.settings, prom=rt.prom, jaeger=rt.jaeger, k8s=rt.reader, actuator=act, store=store
        )
        # The SLO checker must read the series the baseline was folded from (detector rate window).
        return dataclasses.replace(deps, slo_source=rt.builder)

    return InProcessBrain(brain_store_path(rt.settings), factory)


def _sigterm_to_exit() -> None:
    """SIGTERM (`remote-runner.sh stop`, systemd) unwinds like Ctrl-C: the incident's `finally`
    cleanup still removes the fault and undoes leftover actions (or keeps them on record).

    One-shot: the FIRST SIGTERM / SIGINT raises KeyboardInterrupt; every later one is logged and
    ignored, so a second signal (an impatient operator, systemd's stop sequence) can never break
    the cleanup that the first one started (minutes: undo, rollout settle, health up to 600 s)."""
    signal.signal(signal.SIGTERM, _one_shot_handler([]))
    signal.signal(signal.SIGINT, signal.getsignal(signal.SIGTERM))


def _one_shot_handler(fired: list[int]) -> Any:
    def handler(signum: int, frame: Any) -> None:
        if fired:
            log.warning("signal_ignored_cleanup_in_progress", signal=signum, first=fired[0])
            typer.echo(f"signal {signum} ignored: the cleanup of the interrupted incident is running")
            return
        fired.append(signum)
        raise KeyboardInterrupt(f"signal {signum}")

    return handler


def _check_run(rt: Runtime, configuration: str, llm: str | None, mode: str, brain: str) -> None:
    llms = _llms(rt)
    errors = validate_run(configuration, llm, mode, llms.providers)
    if errors:
        raise typer.BadParameter("; ".join(f"{k}: {v}" for k, v in errors.items()))
    if llm is not None and llms.providers[llm].model == PLACEHOLDER_MODEL:
        raise typer.BadParameter(f"LLM {llm!r} is a placeholder in configs/llms.yaml (ADR-002)")
    if mode == "human-approve" and brain != "http":
        raise typer.BadParameter("mode human-approve needs --brain http (approvals arrive over HTTP)")


def _summary(record: IncidentRecord) -> dict[str, Any]:
    rm = remediation_metrics_for(record)
    sc = record.scenario
    return {
        "run_id": record.run_id,
        "configuration": record.configuration,
        "llm": record.llm.model if record.llm else None,
        "mode": record.mode,
        "status": record.outcome.status,
        "reason": record.outcome.reason,
        "trigger": record.detection.trigger if record.detection else None,
        "detection_latency_s": record.detection.latency_s if record.detection else None,
        "top3": [r.service for r in record.ranking.ranks[:3]] if record.ranking else None,
        "rank_of_truth": record.ranking.rank_of(sc.target) if record.ranking else None,
        "actions": [f"{a.action}:{a.target}:{a.state}" for a in record.actions],
        "recovered": record.outcome.recovered,
        "mttr_s": rm.mttr_s,
        "escalation_reason": record.outcome.escalation_reason,
        "cost_usd": record.agent.cost_usd if record.agent else None,
        "undone_at_cleanup": [u["action"] for u in record.cleanup.undone_actions] if record.cleanup else [],
        "healthy_after_s": record.cleanup.healthy_after_s if record.cleanup else None,
    }


@app.command()
def run(
    scenario_id: str,
    *,
    configuration: str = typer.Option("a", help="a | b | v | g | full"),
    llm: str | None = typer.Option(None, help="claude | gemini | ollama | fake (b, v, full; none for a, g)"),
    mode: str = typer.Option("auto", help="auto | dry-run | human-approve (v is always dry-run)"),
    brain: str = typer.Option("inprocess", help="inprocess | http (http is required for human-approve)"),
    experiment: str = typer.Option("adhoc", help="experiment id → results/raw/<experiment>/"),
    seed: int = 42,
    seq: int = 1,
) -> None:
    """Run one complete incident and write its record."""
    rt = runtime()
    if configuration == "v":
        mode = "dry-run"
    _check_run(rt, configuration, llm, mode, brain)
    sc = by_id(rt.scenarios, scenario_id)
    _local_lock(rt, f"run {scenario_id} --configuration {configuration}")
    deps = incident_deps(rt)
    _sigterm_to_exit()
    try:
        record = run_incident(
            sc,
            build_fault(sc, rt.fault_ctx),
            deps,
            experiment_id=experiment,
            configuration=configuration,  # type: ignore[arg-type]
            seed=seed,
            seq=seq,
            llm=llm,
            mode=mode,
            brain=make_brain(rt, brain) if configuration != "a" else None,
        )
    except PreflightError as exc:
        typer.echo(f"REFUSED: {exc}")
        raise typer.Exit(code=2) from None
    finally:
        _release_lease(deps)
    typer.echo(_dump(_summary(record)))
    problems = cleanup_problems(record)
    if problems:
        typer.echo(f"WARNING: stand may not be clean: {problems}")
        raise typer.Exit(code=3)


def _csv_list(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def _halt(message: str) -> NoReturn:
    typer.echo(f"HALT: {message}")
    raise typer.Exit(code=3)


def _refuse(message: str) -> NoReturn:
    typer.echo(f"REFUSED: {message}")
    raise typer.Exit(code=2)


def _release_lease(deps: IncidentDeps) -> None:
    if isinstance(deps.lease, RunLease):
        deps.lease.release()


_LOCK: RunnerLock | None = None  # held for the process lifetime (released by the kernel at exit)


def _local_lock(rt: Runtime, what: str) -> None:
    """One runner per stand on this host: exclusive flock on results/raw/.active/runner.lock."""
    global _LOCK  # noqa: PLW0603
    if _LOCK is not None:  # this process already holds it (several commands in one process: tests)
        return
    lock = RunnerLock(rt.settings.results_dir)
    try:
        lock.acquire(what)
    except RunnerLockedError as exc:
        _refuse(str(exc))
    _LOCK = lock


# Escalations of an `error` run that mean the LLM / actuator side is broken, not the incident: three
# such runs in a row halt the matrix (circuit breaker) instead of burning the rest of the plan.
INFRA_ESCALATIONS: frozenset[str] = frozenset(
    {
        "llm_unavailable",
        "llm_error",
        "agent_error",
        "actuator_unavailable",
        "before_unavailable",
        "actuator_refused",
    }
)
CIRCUIT_BREAKER_RUNS = 3


def infra_failure(record: IncidentRecord) -> bool:
    """An `error` run whose escalation says the LLM / actuator side failed (circuit breaker)."""
    return record.outcome.status == "error" and record.outcome.escalation_reason in INFRA_ESCALATIONS


# An LLM error naming the provider's daily quota (Gemini free tier, `llm/gemini_adapter.py`:
# `LLMUnavailable("gemini daily quota exhausted: ...")`) halts the matrix at once: nothing succeeds
# before the quota resets, so the circuit breaker's three runs would only be burnt.
DAILY_QUOTA_MARK = "daily quota"


def llm_daily_quota(record: IncidentRecord) -> bool:
    """An infrastructure-error run whose LLM failed on the provider's daily quota."""
    if not infra_failure(record):
        return False
    texts = [record.outcome.reason or ""]
    if record.agent is not None:
        texts += [record.agent.abstain_reason or "", *(r or "" for r in record.agent.abstain_reasons)]
    return any(DAILY_QUOTA_MARK in t for t in texts)


def llm_probe(llm: str, llms_file: LLMsFile, charge: bool = True) -> tuple[bool, str, dict[str, Any]]:
    """One tiny completion (at most 1 API call): (ok, one-line message, details). Never the key."""
    cfg = llms_file.providers[llm]
    if cfg.provider == "ollama" and (
        cfg.model == PLACEHOLDER_MODEL or not os.environ.get(cfg.host_env or "OLLAMA_HOST")
    ):
        return (
            False,
            f"{llm}: placeholder — no Ollama host / model chosen yet (ADR-002); set "
            f"{cfg.host_env or 'OLLAMA_HOST'} and the model in configs/llms.yaml first.",
            {},
        )
    try:
        adapter = make_adapter(llm, llms_file, os.environ)
        if cfg.provider == "fake":
            from rcagent_core.llm.base import LLMReply  # noqa: PLC0415

            adapter.script = [  # type: ignore[attr-defined]
                LLMReply(text="ok", tokens_in=12, tokens_out=1, latency_ms=0, stop_reason="end_turn")
            ]
        t0 = time.monotonic()
        reply = adapter.complete(
            "You are a connectivity check. Answer with one word.",
            [Message(role="user", content="Reply with the single word: ok")],
            [],
            None,
        )
    except (LLMError, LLMUnavailable) as exc:
        detail = " ".join(str(exc).split())[:300]
        return False, f"{llm} ({cfg.provider}/{cfg.model}) FAILED: {type(exc).__name__}: {detail}", {}
    wall_ms = int((time.monotonic() - t0) * 1000)
    usd = reply_cost_usd(reply, cfg)
    if usd and charge:
        Budget(caps=llms_file.caps).charge(f"llm-check-{_now_tag()}", usd)
    details = {
        "llm": llm,
        "provider": cfg.provider,
        "model": cfg.model,
        "text": reply.text[:80],
        "stop_reason": reply.stop_reason,
        "tokens_in": reply.tokens_in,
        "tokens_out": reply.tokens_out,
        "cost_usd": round(usd, 6),
        "latency_ms": reply.latency_ms,
        "wall_ms": wall_ms,
    }
    return True, f"{llm} ({cfg.provider}/{cfg.model}) ok in {wall_ms} ms", details


def config_changes(deps: IncidentDeps, records: list[IncidentRecord]) -> list[str]:
    """Run ids of earlier records whose config digest differs from what this invocation would record
    for the same (configuration, LLM) — `incident.config_digest`."""
    changed: list[str] = []
    for r in records:
        run = r.config_snapshot.get("run")
        llm_name = run.get("llm") if isinstance(run, dict) else None
        expected = config_digest(
            run_config_snapshot(deps.config_snapshot, r.configuration, llm_name, deps.policy, deps.llms)
        )
        theirs = r.config_snapshot.get("config_digest") or config_digest(r.config_snapshot)
        if theirs != expected:
            changed.append(r.run_id)
    return changed


@app.command()
def matrix(  # noqa: PLR0912, PLR0915  one loop with its resume / halt handling
    *,
    experiment: str = typer.Option(..., help="experiment id → results/raw/<experiment>/"),
    runs: int | None = typer.Option(None, help="runs (seq) per scenario and variant"),
    runs_per_fault: int | None = typer.Option(
        None,
        help="runs per fault type and variant, spread over its targets (10 → 4/3/3); overrides --runs; "
        "default when neither is given: runs_per_fault of experiment.yaml, else --runs 3",
    ),
    configurations: str | None = typer.Option(None, help="e.g. a,b,v,g,full (default: experiment.yaml)"),
    llms: str | None = typer.Option(None, help="e.g. claude,gemini (default: experiment.yaml)"),
    configuration: str | None = typer.Option(None, help="deprecated alias of --configurations (one)"),
    seed: int = 42,
    only_fault: str | None = typer.Option(None, help="restrict to one fault type"),
    pause_s: int = typer.Option(60, help="pause between incidents"),
    brain: str = typer.Option("inprocess", help="inprocess | http"),
    plan_only: bool = typer.Option(False, "--plan-only", help="print the plan and exit"),
    allow_dirty: bool = typer.Option(
        False, "--allow-dirty", help="run with an unknown or uncommitted code version (recorded)"
    ),
    allow_config_change: bool = typer.Option(
        False,
        "--allow-config-change",
        help="resume although earlier records of the experiment have another config digest (recorded)",
    ),
) -> None:
    """Run scenarios x configurations x LLMs x runs in a seeded, Williams-balanced order (protocol §4).

    (a) and (g) run once per (scenario, seq) with llm=null. Resumable: (scenario, configuration, llm,
    seq) pairs with a completed record are skipped; error and aborted runs are re-run on the next
    invocation.

    Refuses to start (exit 2): another runner on this host (results/raw/.active/runner.lock) or on
    the cluster (run lease); unknown or dirty code version (`--allow-dirty`); an LLM of the plan that
    fails a one-call probe (`llm-check`; fake skipped); an actuator that is not healthy, has open
    actions, has the kill switch on or enforces another policy (digest); earlier records of the
    experiment with another config digest (`--allow-config-change`).

    Halts (exit code 3) when the stand is not clean before a run (preflight: faults or leftover
    actions on record, stand integrity), when a run is aborted (LLM budget or kill switch), when a
    cleanup did not restore the stand (undo failed, health check failed), at once when an LLM's daily
    quota is exhausted (`llm_daily_quota`), and after `CIRCUIT_BREAKER_RUNS` consecutive `error` runs
    with an LLM / actuator escalation."""
    rt = runtime()
    exp_cfg = ExperimentConfig.load_yaml(rt.settings.configs_dir / "experiment.yaml")
    confs = _csv_list(configurations or configuration or ",".join(exp_cfg.configurations))
    llm_names = _csv_list(llms) if llms is not None else list(exp_cfg.llms)
    mode = exp_cfg.mode
    unknown = [c for c in confs if c not in CONFIGURATIONS]
    if unknown:
        raise typer.BadParameter(f"unknown configurations {unknown}; known: {list(CONFIGURATIONS)}")
    uses_llm = any(c in ("b", "v", "full") for c in confs)
    if any(c not in ("a", "g") for c in confs):
        if not llm_names:
            raise typer.BadParameter("configurations b, v, full need at least one LLM (--llms)")
        for name in llm_names:
            _check_run(rt, "full", name, "dry-run" if mode == "dry-run" else mode, brain)
    if runs is None and runs_per_fault is None:
        runs_per_fault = exp_cfg.runs_per_fault  # the protocol default (experiment.yaml)
    if runs is None and runs_per_fault is None:
        runs = 3
    scenarios_ = [s for s in rt.scenarios if only_fault is None or s.fault_type == only_fault]
    plan = expand_plan(scenarios_, confs, llm_names, runs=runs or 0, seed=seed, runs_per_fault=runs_per_fault)
    n_variants = len(variants(confs, llm_names))
    blocks = len(plan) // max(1, n_variants)
    spread = f"{runs_per_fault} runs per fault type" if runs_per_fault is not None else f"{runs} seq"
    typer.echo(
        f"plan: {len(scenarios_)} scenarios, {spread} = {blocks} (scenario, seq) blocks x {n_variants} "
        f"variants = {len(plan)} incidents (configurations {confs}, llms {llm_names}, mode {mode}, "
        f"seed {seed})"
    )
    if plan_only:
        for i, item in enumerate(plan, start=1):
            typer.echo(
                f"[{i}/{len(plan)}] {item.scenario.id} {item.configuration} {item.llm or '-'} "
                f"seq={item.seq} pos={item.block_position}"
            )
        return

    # ---- refusals before anything touches the stand
    _local_lock(rt, f"matrix --experiment {experiment}")
    commit, dirty, source = code_version()
    if commit is None or dirty is not False:
        why = "unknown" if commit is None else ("dirty" if dirty else "of unknown cleanliness")
        if not allow_dirty:
            _refuse(
                f"code version {commit or '?'} is {why} (source: {source}); commit the tree (and re-run "
                "remote-runner.sh sync), or pass --allow-dirty (recorded in every record)"
            )
        typer.echo(f"WARNING: --allow-dirty: code version {commit or '?'} is {why} (source: {source})")
    deps = incident_deps(rt)
    if any(c != "a" for c in confs) and deps.golden_present is not None and not deps.golden_present():
        _halt(NO_GOLDEN)  # checked up front, not at the first non-(a) incident
    llms_file = deps.llms or _llms(rt)
    if uses_llm:
        for name in llm_names:
            if llms_file.providers[name].provider == "fake":
                continue
            ok, message, _ = llm_probe(name, llms_file)
            typer.echo(f"llm preflight: {message}")
            if not ok:
                others = [n for n in llm_names if n != name]
                hint = f" --llms {','.join(others)}" if others else " another LLM"
                _refuse(f"LLM {name} failed its preflight; fix it (key, credit, quota) or run with{hint}")
    if any(c != "a" for c in confs):
        try:
            health = runner_actuator().health_info()
        except ActuatorError as exc:
            _refuse(f"actuator not reachable ({exc}); start it (remote-runner.sh actuator-start)")
        policy_digest = deps.policy.digest() if deps.policy is not None else ""
        problems = actuator_ready_problems(health, policy_digest)
        if problems:
            _refuse("actuator not ready: " + "; ".join(problems))
        deps.config_snapshot["actuator"] = {
            "policy_digest": health.get("policy_digest"),
            "version": health.get("version"),
        }
    earlier = list(deps.store.iter_records(experiment))
    changed = config_changes(deps, earlier)
    if changed:
        if not allow_config_change:
            _refuse(
                f"{len(changed)} earlier record(s) of {experiment} have another config digest (policy, LLM "
                f"entry, prompts, detector or experiment.yaml changed), e.g. {changed[:3]}; use a new "
                "experiment id, or --allow-config-change (recorded)"
            )
        typer.echo(f"WARNING: --allow-config-change: {len(changed)} earlier record(s) have another config")
    if deps.lease is not None:
        try:
            deps.lease.acquire("")
        except LeaseError as exc:
            _refuse(f"run lease: {exc}")

    brain_client = make_brain(rt, brain) if any(c != "a" for c in confs) else None
    done = {record_key(r) for r in earlier if r.outcome.status == "completed"}
    invocation = _now_tag()
    matrix_args = {
        "runs": runs,
        "runs_per_fault": runs_per_fault,
        "configurations": confs,
        "llms": llm_names,
        "pause_s": pause_s,
        "only_fault": only_fault,
        "seed": seed,
        "brain": brain,
        "allow_dirty": allow_dirty,
        "allow_config_change": allow_config_change,
        "code_version_source": source,
    }
    cache = BaselineCache()
    total, skipped = len(plan), 0
    infra_streak: list[str] = []
    _sigterm_to_exit()
    try:
        for i, item in enumerate(plan, start=1):
            if item.key in done:
                skipped += 1
                continue
            sc = item.scenario
            typer.echo(f"[{i}/{total}] {sc.id} {item.configuration} {item.llm or '-'} seq={item.seq}")
            try:
                record = run_incident(
                    sc,
                    build_fault(sc, rt.fault_ctx),
                    deps,
                    experiment_id=experiment,
                    configuration=item.configuration,
                    seed=seed,
                    seq=item.seq,
                    llm=item.llm,
                    mode=mode,
                    brain=brain_client if item.configuration != "a" else None,
                    baseline_cache=cache,
                    run_meta={
                        "block_position": item.block_position,
                        "invocation": invocation,
                        "plan_seed": seed,
                        "matrix_args": matrix_args,
                    },
                )
            except PreflightError as exc:
                _halt(f"stand not clean before {sc.id} {item.configuration} seq={item.seq}: {exc}")
            except Exception as exc:
                log.exception("matrix_incident_crashed", scenario=sc.id, seq=item.seq)
                typer.echo(f"    -> CRASHED {type(exc).__name__}: {exc}; cleaning the stand and continuing")
                for state in rt.active.all():
                    undo_fault(rt, state)
                keep = deps.lease.protected_run_labels() if isinstance(deps.lease, RunLease) else set()
                rt.chaos.cleanup_all(keep_run_labels=keep)
                time.sleep(pause_s)
                continue  # the next preflight halts if the stand is still not clean
            _print_progress(record, item)
            if record.outcome.status == "aborted":
                _halt(
                    f"{record.run_id} was aborted "
                    f"({record.outcome.escalation_reason or record.outcome.reason}): the LLM budget cap or "
                    "the actuator kill switch stopped it. Fix the cause (budget day / kill switch) and "
                    "re-run the same command: completed runs are skipped, this one is re-run."
                )
            problems = cleanup_problems(record)
            if problems:
                _halt(
                    f"cleanup of {record.run_id} did not restore the stand: {problems}. Inspect the stand, "
                    "run `runner cleanup` (retries leftover undos), then re-run the same command."
                )
            if llm_daily_quota(record):
                _halt(
                    f"{record.run_id}: the LLM's daily quota is exhausted "
                    f"({record.outcome.escalation_reason}); the Gemini free-tier RPD resets at midnight "
                    "Pacific time. Re-run the same command after the reset (completed runs are skipped, "
                    "this one is re-run)."
                )
            infra_streak = [*infra_streak, record.run_id] if infra_failure(record) else []
            if len(infra_streak) >= CIRCUIT_BREAKER_RUNS:
                _halt(
                    f"{CIRCUIT_BREAKER_RUNS} consecutive runs ended in error with an LLM / actuator "
                    f"escalation ({record.outcome.escalation_reason}): {infra_streak}. Check the LLM "
                    "(runner llm-check) and the actuator, then re-run the same command (they are re-run)."
                )
            if i < total:
                time.sleep(pause_s)
    finally:
        _release_lease(deps)
    typer.echo(f"matrix done: {total - skipped} executed, {skipped} skipped (already on disk)")


def _print_progress(record: IncidentRecord, item: PlanItem) -> None:
    trig = record.detection.trigger if record.detection else None
    rank = record.ranking.rank_of(item.scenario.target) if record.ranking else None
    acts = ",".join(f"{a.action}:{a.target}:{a.state}" for a in record.actions) or "-"
    typer.echo(
        f"    -> {record.outcome.status} trigger={trig} rank={rank} actions={acts} "
        f"recovered={record.outcome.recovered} escalation={record.outcome.escalation_reason}"
    )


@app.command("llm-check")
def llm_check(
    llm: str = typer.Option(..., help="claude | gemini | ollama | fake"),
) -> None:
    """One tiny completion: prints model, tokens, cost and latency (never the key). Charged to the
    budget ledger as incident `llm-check-<UTC stamp>`."""
    s = Settings()
    llms = load_llms(default_llms_path(s.configs_dir))
    if llm not in llms.providers:
        raise typer.BadParameter(f"unknown LLM {llm!r}; known: {sorted(llms.providers)}")
    ok, message, details = llm_probe(llm, llms)
    if not ok and not details and message.startswith(f"{llm}: placeholder"):
        typer.echo(message)
        return
    if not ok:
        typer.echo(message)
        raise typer.Exit(code=1)
    typer.echo(_dump(details))


@app.command()
def export(
    experiment: list[str] = typer.Option(  # noqa: B008  typer idiom
        ..., help="experiment id(s); several are merged into one report"
    ),
    name: str | None = typer.Option(None, help="output name (default: first experiment id)"),
    exclude: list[str] = typer.Option(  # noqa: B008  typer idiom
        [],
        help="run ids to leave out (e.g. runs invalidated by an operator-side outage); listed in the report",
    ),
) -> None:
    """Aggregate experiment(s) into results/aggregated/<name>.csv, <name>-summary.csv and <name>.md
    (per configuration x LLM x fault type and per configuration x LLM; never overwrites: an existing
    name gets a UTC stamp suffix)."""
    s = Settings()
    store = RunStore(s.results_dir)
    all_records = [r for e in experiment for r in store.iter_records(e)]
    records = [r for r in all_records if r.run_id not in set(exclude)]
    excluded = [r.run_id for r in all_records if r.run_id in set(exclude)]
    if not records:
        raise typer.BadParameter(f"no records for experiment(s) {experiment!r}")
    runs_csv, summary_csv, md_path, table = write_export(
        records,
        s.results_dir / "aggregated",
        name or experiment[0],
        sources=list(experiment),
        excluded=excluded,
    )
    typer.echo(f"written {runs_csv}, {summary_csv} and {md_path}")
    for (conf, llm_name, fault), summ in table:
        if fault == "all":
            typer.echo(
                f"{conf:>4} {llm_name:>7}: n={summ['n']} AC@1={summ.get('ac1')} "
                f"recovered={summ.get('recovered_share')} MTTR={summ.get('mttr_s')}"
            )


@app.command()
def report(
    *,
    experiment: list[str] = typer.Option(  # noqa: B008  typer idiom
        ..., help="experiment id(s); several are merged into one report"
    ),
    name: str | None = typer.Option(None, help="output name (default: first experiment id)"),
    exclude: list[str] = typer.Option([], help="run ids to leave out; listed in the report"),  # noqa: B008
    exclude_llm: list[str] = typer.Option(  # noqa: B008  typer idiom
        [], help="LLM configurations to leave out entirely (e.g. claude: Sonnet 5.5 before 2026-10-08)"
    ),
    local: str = typer.Option("ollama", help="the local LLM of hypothesis H3"),
    n_boot: int = typer.Option(N_BOOT, help="bootstrap resamples"),
) -> None:
    """Paired comparisons (McNemar, Wilcoxon, paired bootstrap; Holm) and per-slice bootstrap CIs
    into results/aggregated/<name>-stats.md, <name>-stats.csv and <name>-cis.csv (protocol §7;
    never overwrites)."""
    s = Settings()
    store = RunStore(s.results_dir)
    all_records = [r for e in experiment for r in store.iter_records(e)]
    dropped = {r.run_id for r in all_records if r.run_id in set(exclude) or record_llm(r) in set(exclude_llm)}
    records = [r for r in all_records if r.run_id not in dropped]
    if not records:
        raise typer.BadParameter(f"no records for experiment(s) {experiment!r}")
    llms = sorted({llm for r in records if (llm := record_llm(r)) is not None})
    md, stats_csv, cis_csv = write_stats_report(
        records,
        s.results_dir / "aggregated",
        name or experiment[0],
        llms=llms,
        local=local if local in llms else None,
        sources=list(experiment),
        excluded=sorted(dropped),
        n_boot=n_boot,
    )
    typer.echo(f"written {md}, {stats_csv} and {cis_csv} ({len(records)} runs, LLMs {llms})")


@app.command()
def rerank(
    experiment: str = typer.Option(..., help="source experiment (raw records are left untouched)"),
    out: str | None = typer.Option(None, help="target experiment id (default: <experiment>-rr-<features>)"),
) -> None:
    """Recompute rankings of recorded incidents with the current feature set (ADR-016)."""
    from rcagent_core.features import FEATURES_VERSION  # noqa: PLC0415  (keeps the CLI import light)

    rt = runtime()
    cfg = DetectorConfig.load(rt.settings.configs_dir / "detector.yaml")
    target = out or f"{experiment}-rr-{FEATURES_VERSION}"
    n = rerank_experiment(
        RunStore(rt.settings.results_dir),
        experiment,
        target,
        builder=rt.builder,
        localizer=BaroLocalizer(),
        cfg=cfg,
    )
    typer.echo(f"re-ranked {n} records into results/raw/{target}/")


@app.command("calibrate-detector")
def calibrate_detector(minutes: int = 30) -> None:
    """Run the detector against the healthy stand and count (false) triggers per mode (protocol §8)."""
    rt = runtime()
    deps = incident_deps(rt)
    baseline, notes = measure_stable_baseline(rt.builder, minutes=deps.experiment_cfg.baseline_minutes)
    results: dict[str, Any] = {
        "t_start": datetime.now(UTC).isoformat(),
        "minutes": minutes,
        "baseline_p99_ms": baseline.p99_ms["frontend"],
        "baseline_notes": notes,
        "config": deps.detector_cfg.model_dump(),
        "triggers": [],
        "ticks": 0,
        "slo_breach_ticks": 0,
        "ticks_with_recent_cp": 0,
    }
    detector = Detector(rt.builder, deps.detector_cfg, baseline)
    deadline = datetime.now(UTC) + timedelta(minutes=minutes)
    while datetime.now(UTC) < deadline:
        now = datetime.now(UTC)
        detection, info = detector.evaluate_once(now)
        results["ticks"] += 1
        results["slo_breach_ticks"] += int(info["slo_consecutive"] > 0)
        if detection is not None:
            results["triggers"].append(
                {
                    "t": now.isoformat(),
                    "trigger": detection.trigger,
                    "bocpd_index": detection.bocpd_index,
                    **info,
                }
            )
            detector.gate = SloGate(deps.detector_cfg.slo, baseline)  # reset and keep watching
        time.sleep(deps.detector_cfg.poll_seconds)
    results["false_triggers_per_hour"] = len(results["triggers"]) * 60 / minutes
    out = _stand_dir(rt) / f"detector-calibration-{_now_tag()}.json"
    out.write_text(_dump(results))
    typer.echo(_dump({k: v for k, v in results.items() if k != "config"}))
    typer.echo(f"written {out}")


if __name__ == "__main__":
    app()
