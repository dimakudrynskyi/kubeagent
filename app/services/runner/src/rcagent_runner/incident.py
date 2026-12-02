"""The incident loop: baseline → revisions → inject → detect → localize → remediate → cleanup → record.

Configuration (a) stops after the ranking and observes the fault for `observe_seconds`; (b), (v),
(g) and (full) hand the incident to the brain (`BrainClient`), whose result (agent trace, policy
checks, actions, SLO checks, rollbacks, outcome) is merged into the record. (b) has no localizer:
no ranking is computed and none is passed to the brain.

Dependencies are injected (fault, detector factory, localizer, builder, store, clock, brain,
actuator undo) so the loop is unit-tested with fakes; the CLI and the runner API wire the real
clients. Any failure still produces a record with outcome.status="error" and still runs cleanup (raw
data is never lost, the stand is never left faulty). Progress events (`progress(stage, detail)`, best
effort) feed the runner API / UI: baseline, injected, detecting, detected, ranked, remediating,
cleanup, record_written, failed.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Any, Protocol

import yaml

from rcagent_brain.models import BrainLimits, RemediateRequest, RemediateResult
from rcagent_core import __version__ as core_version
from rcagent_core.detector import Detector, DetectorConfig
from rcagent_core.features import FeatureMatrixBuilder, index_at
from rcagent_core.llm.base import LLMsFile
from rcagent_core.localizer import BaroLocalizer
from rcagent_core.logging import get_logger
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import (
    ActionMode,
    ActionRecord,
    AgentTrace,
    Baseline,
    Cleanup,
    Configuration,
    Detection,
    GroundTruth,
    IncidentRecord,
    LLMRef,
    Load,
    Outcome,
    PolicyCheck,
    Ranking,
    RollbackRecord,
    Scenario,
    SloCheck,
    Versions,
)
from rcagent_core.store import RunStore
from rcagent_runner.actuator import ActuatorOps, undo_candidates
from rcagent_runner.baseline import (
    BaselineRejectedError,
    HealthConfig,
    HealthResult,
    measure_stable_baseline,
    wait_healthy,
)
from rcagent_runner.brain_client import BrainClient, BrainError
from rcagent_runner.faults.base import Fault
from rcagent_runner.faults.deploy import BadDeployFault
from rcagent_runner.keeper import STOP_TIMEOUT_ERROR, FaultKeeper, KeeperEvent, PodLister
from rcagent_runner.runspec import effective_mode, new_run_id
from rcagent_runner.state import ActiveFault, ActiveFaultStore

log = get_logger(__name__)


Progress = Callable[[str, dict[str, Any]], None]
PROXY_DEPLOYMENT = "frontend-proxy"  # traffic_limit is applied (and undone) by restarting it
POST_DETECTION_WAIT_S = 60  # the localizer window ends 60 s after detection; (b) has no localizer


class PreflightError(RuntimeError):
    """The stand is not in a state to start an incident (active faults or leftover actions on
    record, stand integrity, run id taken). Nothing was injected and no record is written."""


@dataclass
class ExperimentConfig:
    load: Load
    baseline_minutes: int = 5
    baseline_reuse_minutes: int = 15
    observe_seconds: int = 60  # configuration (a) only
    clean_gap_seconds: int | None = None  # min clean time before injection; None = baseline_minutes
    baseline_frontend_p99_max_ms: float = 200.0  # absolute cap of the plausible baseline (baseline_p99_limit)
    baseline_frontend_max_factor: float = 2.0  # plausible baseline <= factor x calibration (ADR-027)
    t_max_incident_seconds: int = 1800  # from t_inject; the brain's deadline_at (ADR-025)
    remediation_timeout_seconds: int = 1800  # the brain's own cap; = T_max, deadline_at governs (ADR-025)
    configurations: list[str] = field(default_factory=lambda: ["a", "b", "v", "g", "full"])
    llms: list[str] = field(default_factory=lambda: ["claude", "gemini"])
    mode: str = "auto"
    runs_per_fault: int | None = None  # matrix default size (protocol §4); None = use --runs
    health: HealthConfig = field(default_factory=HealthConfig)

    @classmethod
    def load_yaml(cls, path: Path) -> ExperimentConfig:
        raw: dict[str, Any] = yaml.safe_load(path.read_text())
        h = raw.get("health", {})
        return cls(
            load=Load(**raw["load"]),
            baseline_minutes=int(raw.get("baseline_minutes", 5)),
            baseline_reuse_minutes=int(raw.get("baseline_reuse_minutes", 15)),
            observe_seconds=int(raw.get("observe_seconds", 60)),
            clean_gap_seconds=int(raw["clean_gap_seconds"]) if raw.get("clean_gap_seconds") else None,
            baseline_frontend_p99_max_ms=float(raw.get("baseline_frontend_p99_max_ms", 200.0)),
            baseline_frontend_max_factor=float(raw.get("baseline_frontend_max_factor", 2.0)),
            t_max_incident_seconds=int(raw.get("t_max_incident_seconds", 1800)),
            remediation_timeout_seconds=int(raw.get("remediation_timeout_seconds", 1800)),
            configurations=[str(c) for c in raw.get("configurations", ["a", "b", "v", "g", "full"])],
            llms=[str(x) for x in raw.get("llms", ["claude", "gemini"])],
            mode=str(raw.get("mode", "auto")),
            runs_per_fault=int(raw["runs_per_fault"]) if raw.get("runs_per_fault") is not None else None,
            health=HealthConfig(
                checks=int(h.get("checks", 5)),
                interval_seconds=int(h.get("interval_seconds", 20)),
                timeout_seconds=int(h.get("timeout_seconds", 600)),
                p99_factor=float(h.get("p99_factor", 1.2)),
                error_rate=float(h.get("error_rate", 0.01)),
            ),
        )


def in_place_restarts(events: list[KeeperEvent]) -> int:
    """Count keeper `pods_changed` events where a pod kept its name and only its restart count grew
    (OOM kill, liveness failure). Pod replacements by a rollout (bad_deploy) are not counted."""
    n = 0
    for e in events:
        if e.kind != "pods_changed":
            continue
        new_names = {sig.split("#", 1)[0] for sig in e.detail.get("new", [])}
        gone_names = {sig.split("#", 1)[0] for sig in e.detail.get("gone", [])}
        if new_names & gone_names:
            n += 1
    return n


APP_DIR = Path(__file__).resolve().parents[4]  # app/ (services/runner/src/rcagent_runner/incident.py)
GIT_COMMIT_FILE = ".git-commit"  # written by `remote-runner.sh sync` (the server has no .git)


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], capture_output=True, text=True, timeout=5, check=False, cwd=APP_DIR
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def git_stamp() -> dict[str, Any]:
    """The code version of app/ from git: `{commit, dirty, diff_stat_sha256}` (commit None without
    git). `dirty` = `git status --porcelain -- .` in app/ is not empty (modified, staged or untracked
    non-ignored files under app/); `diff_stat_sha256` = sha256 of `git diff HEAD --stat -- .` (the
    same bytes `remote-runner.sh sync` hashes into app/.git-commit)."""
    head = _git("rev-parse", "--short", "HEAD")
    if head is None or not head.strip():
        return {"commit": None, "dirty": None, "diff_stat_sha256": None}
    status = _git("status", "--porcelain", "--", ".")
    stat = _git("diff", "HEAD", "--stat", "--", ".") or ""
    return {
        "commit": head.strip(),
        "dirty": None if status is None else bool(status.strip()),
        "diff_stat_sha256": hashlib.sha256(stat.encode()).hexdigest(),
    }


def code_version() -> tuple[str | None, bool | None, str]:
    """(commit, dirty, source) of the running code, in this order of precedence:
    env `GIT_COMMIT` (+ `GIT_DIRTY` = 1/true/0/false) → `app/.git-commit` (JSON written by
    `remote-runner.sh sync` from the operator's checkout) → `git` in app/. Unknown = (None, None, ...)."""
    env_commit = os.environ.get("GIT_COMMIT", "").strip()
    if env_commit:
        raw = os.environ.get("GIT_DIRTY", "").strip().lower()
        dirty = True if raw in ("1", "true", "yes") else False if raw in ("0", "false", "no") else None
        return env_commit, dirty, "env"
    stamp_file = APP_DIR / GIT_COMMIT_FILE
    if stamp_file.is_file():
        try:
            data = json.loads(stamp_file.read_text())
            commit = data.get("commit") or None
            dirty = data.get("dirty")
            return commit, dirty if isinstance(dirty, bool) else None, str(stamp_file.name)
        except (OSError, ValueError):
            log.warning("git_commit_file_unreadable", path=str(stamp_file))
    st = git_stamp()
    return st["commit"], st["dirty"], "git"


def git_commit() -> str | None:
    return code_version()[0]


def versions() -> Versions:
    try:
        baro = pkg_version("fse-baro")
    except Exception:
        baro = "unknown"
    commit, dirty, _ = code_version()
    return Versions(
        rcagent_core=core_version,
        baro=baro,
        k3s="v1.37.1+k3s1",
        chaos_mesh="2.8.4",
        git_commit=commit,
        git_dirty=dirty,
    )


CONFIG_DIGEST_PARTS: tuple[str, ...] = ("policy", "llm", "prompts_digest", "detector", "experiment")


def stable_config(snapshot: dict[str, Any]) -> dict[str, Any]:
    """The parts of a record's `config_snapshot` that must not change within one experiment: the
    policy, the LLM provider entry (`{"name", provider, model, temperature, max_tokens, prices…}`),
    the prompts digest, the detector config and experiment.yaml. Run metadata (seq, invocation,
    matrix args), the golden snapshot, the baseline limit and versions are deliberately left out."""
    return {
        "policy": snapshot.get("policy"),
        "llm": snapshot.get("llm"),
        "prompts_digest": (snapshot.get("prompts") or {}).get("digest"),
        "detector": snapshot.get("detector"),
        "experiment": snapshot.get("experiment"),
    }


def config_digest(snapshot: dict[str, Any]) -> str:
    """sha256 of the canonical JSON of `stable_config(snapshot)` (recorded as
    `config_snapshot["config_digest"]`; `runner matrix` refuses to resume an experiment whose earlier
    records have another digest unless `--allow-config-change`)."""
    canonical = json.dumps(stable_config(snapshot), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def run_config_snapshot(
    base: dict[str, Any],
    configuration: str,
    llm: str | None,
    policy: PolicyConfig | None,
    llms: LLMsFile | None,
) -> dict[str, Any]:
    """The stable parts of a run's snapshot as the runner knows them before the brain answers: the
    policy for every configuration but (a), the LLM provider entry for (b), (v), (full)."""
    snap = dict(base)
    if configuration != "a" and policy is not None:
        snap["policy"] = policy.model_dump(mode="json")
    if configuration not in ("a", "g") and llm is not None and llms is not None and llm in llms.providers:
        snap["llm"] = {"name": llm, **llms.providers[llm].model_dump(mode="json")}
    elif configuration != "a":
        snap["llm"] = None
    return snap


class Lease(Protocol):
    """The cluster run lease (`lease.RunLease`): taken before the preflight, held through cleanup."""

    def acquire(self, run_id: str = "") -> None: ...


@dataclass
class IncidentDeps:
    """Everything the loop needs; real clients in the CLI, fakes in tests."""

    builder: FeatureMatrixBuilder
    pods: PodLister
    localizer: BaroLocalizer
    store: RunStore
    active: ActiveFaultStore
    detector_cfg: DetectorConfig
    experiment_cfg: ExperimentConfig
    detector_factory: Callable[[FeatureMatrixBuilder, DetectorConfig, Baseline], Detector] = Detector
    baseline_fn: Callable[[FeatureMatrixBuilder, int], tuple[Baseline, list[str]]] = lambda b, m: (
        measure_stable_baseline(b, minutes=m)
    )
    health_fn: Callable[[FeatureMatrixBuilder, Baseline, HealthConfig], HealthResult] = wait_healthy
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    sleep: Callable[[float], None] = time.sleep
    config_snapshot: dict[str, Any] = field(default_factory=dict)
    keeper_poll_seconds: float = 5.0
    # `kubectl rollout restart` of a deployment; None = never restart (tests, dry runs). ADR-018.
    restart_target: Callable[[str], int] | None = None
    # Every Deployment's revision (runner-rw list), snapshotted right before injection; None = skip.
    revisions: Callable[[], dict[str, int]] | None = None
    # The actuator's audit list and undo, used at cleanup to restore the stand (`actuator.py`).
    actuator: ActuatorOps | None = None
    # Stand-integrity preflight (`integrity.py`): problems, empty = clean; None = not checked.
    integrity: Callable[[], list[str]] | None = None
    # Plausible upper bound of the baseline frontend p99 (ms); None = not checked (baseline.py).
    baseline_p99_limit_ms: float | None = None
    # Wait until a deployment's rollout is complete and no pod of it is terminating (before the
    # health checks of the cleanup); None = do not wait (tests).
    wait_settled: Callable[[str], int] | None = None
    # Is a golden snapshot recorded? Required for configurations other than (a); None = not checked.
    golden_present: Callable[[], bool] | None = None
    # Stage 3 snapshots passed to the brain (configs/policy.yaml, configs/llms.yaml).
    policy: PolicyConfig | None = None
    llms: LLMsFile | None = None
    # Cluster-scoped run lease (`lease.py`); None = not taken (tests, offline tools).
    lease: Lease | None = None
    # Cleanup waits this long for actions of the incident still open at the actuator (requested,
    # before_recorded, executing) before it undoes what is applied; then they are leftovers (halt).
    open_actions_timeout_s: int = 600
    open_actions_poll_s: float = 5.0


OPEN_ACTION_STATES: tuple[str, ...] = ("requested", "before_recorded", "executing")
OPEN_ACTIONS_NOTE = "actions still open at the actuator"

PLAUSIBILITY_ATTEMPTS = 6
PLAUSIBILITY_RETRY_S = 60
BASELINE_SETTLE_S = 30  # the baseline window starts this long after the last cleanup end


def ceil_second(t: datetime) -> datetime:
    """`t` rounded UP to the next whole second (unchanged when already whole).

    The baseline window is measured on whole seconds (`measure_baseline` drops the microseconds of
    its end), so a clean-period start with microseconds made the first window start up to 1 s too
    early and the first attempt after every cleanup was rejected (smoke3 07.10.2026: window start
    08:10:11 < allowed 08:10:11.266804; ADR-027)."""
    whole = t.replace(microsecond=0)
    return whole if whole == t else whole + timedelta(seconds=1)


def implausible(baseline: Baseline, limit_ms: float | None, not_before: datetime | None) -> str | None:
    """Why a measured baseline cannot be the healthy reference (None = plausible)."""
    if not_before is not None and baseline.t_from < not_before:
        return f"window starts {baseline.t_from.isoformat()} before the clean period {not_before.isoformat()}"
    p99 = baseline.p99_ms.get("frontend")
    if limit_ms is not None and p99 is not None and p99 > limit_ms:
        return f"frontend p99 {p99:.1f} ms > plausible max {limit_ms:.0f} ms (fault residue in the window?)"
    return None


class BaselineCache:
    """Reuse a fresh baseline across consecutive runs (experiment.yaml: baseline_reuse_minutes).

    A re-measurement never starts inside a window that still holds the previous incident: the
    cache remembers when the stand was last dirty and the measurement itself retries while the
    user-facing p99 series is unstable (fault residue).
    """

    def __init__(self) -> None:
        self.value: Baseline | None = None
        self.dirty_until: datetime | None = None
        self.notes: list[str] = []

    def mark_dirty(self, until: datetime, healthy: bool = True) -> None:
        """The stand was disturbed until `until`; after an unhealthy cleanup the cached baseline is
        dropped (never reused) and the next one is measured afresh."""
        self.dirty_until = until
        if not healthy:
            self.value = None

    def get(self, deps: IncidentDeps, not_before: datetime | None = None) -> Baseline:
        """A baseline whose window starts at or after `not_before` (the clean-period start + settle).

        A cached baseline is reused only while fresh AND its window starts at or after `not_before`;
        otherwise the measurement waits until a whole window fits after `not_before` (and after the
        last cleanup of this process). The result must be plausible (frontend p99 below
        `deps.baseline_p99_limit_ms`, window start not before `not_before`); an implausible one is
        re-measured every `PLAUSIBILITY_RETRY_S` up to `PLAUSIBILITY_ATTEMPTS` times, then
        `BaselineRejectedError` (the runner halts like a failed preflight)."""
        self.notes = []
        now = deps.clock()
        window = timedelta(minutes=deps.experiment_cfg.baseline_minutes)
        reuse = timedelta(minutes=deps.experiment_cfg.baseline_reuse_minutes)
        if self.value is not None and now - self.value.t_to <= reuse:
            if not_before is None or self.value.t_from >= not_before:
                return self.value
            self.notes.append(
                f"cached baseline {self.value.t_from.isoformat()} starts before the clean period "
                f"({not_before.isoformat()}): re-measured"
            )
            self.value = None
        starts = [t for t in (not_before, self.dirty_until) if t is not None]
        if starts:
            wait_s = (max(starts) + window - now).total_seconds()
            if wait_s > 0:
                log.info("baseline_waiting_for_clean_window", seconds=round(wait_s))
                deps.sleep(wait_s)
        for attempt in range(1, PLAUSIBILITY_ATTEMPTS + 1):
            value, notes = deps.baseline_fn(deps.builder, deps.experiment_cfg.baseline_minutes)
            self.notes.extend(notes)
            problem = implausible(value, deps.baseline_p99_limit_ms, not_before)
            if problem is None:
                self.value = value
                return value
            log.warning("baseline_rejected", attempt=attempt, reason=problem)
            self.notes.append(f"baseline attempt {attempt} rejected: {problem}")
            if attempt < PLAUSIBILITY_ATTEMPTS:
                deps.sleep(PLAUSIBILITY_RETRY_S)
        raise BaselineRejectedError(
            f"no plausible baseline after {PLAUSIBILITY_ATTEMPTS} attempts: {self.notes[-1]}"
        )


def _emit(progress: Progress | None, stage: str, **detail: Any) -> None:
    """Best effort: a failing progress sink never fails the incident."""
    if progress is None:
        return
    try:
        progress(stage, detail)
    except Exception as exc:
        log.info("progress_event_failed", stage=stage, error=f"{type(exc).__name__}: {exc}")


def remediation_request(
    *,
    run_id: str,
    configuration: Configuration,
    llm: str | None,
    mode: ActionMode,
    baseline: Baseline,
    detection: Detection,
    ranking: Ranking | None,
    t_inject: datetime,
    revisions: dict[str, int] | None,
    deps: IncidentDeps,
) -> RemediateRequest:
    """The brain's input. (b) never gets a ranking (the localizer is not part of that configuration);
    `deadline_at` = t_inject + T_max_incident (MTTR is right-censored there); `slo_window` = the rate
    window of the SLO series the baseline was folded from."""
    if deps.policy is None:
        raise RuntimeError("IncidentDeps.policy is required for configurations b, v, g, full")
    cfg = deps.experiment_cfg
    return RemediateRequest(
        run_id=run_id,
        configuration=configuration,  # type: ignore[arg-type]  # (a) never reaches the brain
        llm=None if configuration == "g" else llm,
        mode=mode,
        baseline=baseline,
        detection=detection,
        ranking=None if configuration == "b" else ranking,
        deadline_at=t_inject + timedelta(seconds=cfg.t_max_incident_seconds),
        revisions_at_start=revisions,
        policy=deps.policy,
        llms=deps.llms,
        limits=BrainLimits(remediation_timeout_seconds=cfg.remediation_timeout_seconds),
        slo_window=getattr(deps.builder, "slo_window", None),
    )


@dataclass
class Undo:
    """Outcome of the cleanup undo: ids that could not be undone (or not even listed)."""

    leftover: list[str] = field(default_factory=list)
    failed: bool = False  # an undo failed or the actuator list was unreadable


def undo_left_actions(
    run_id: str,
    fallback: list[ActionRecord],
    gt: GroundTruth | None,
    deps: IncidentDeps,
    cleanup: Cleanup,
) -> tuple[Undo, list[ActionRecord] | None]:
    """Stand restore (not a method rollback): undo the actions still applied, as listed by the
    actuator's own audit (`GET /actions?incident_id=`; `actuator.undo_candidates` says which).
    Recorded in `cleanup.undone_actions`, never in `rollbacks`. When the list cannot be read, the
    brain's actions (`fallback`) are used and the undo counts as failed (the stand state is unknown).
    Returns the outcome and the actuator's list (None when unreadable)."""
    undo = Undo()
    listed: list[ActionRecord] | None = None
    if deps.actuator is None:
        candidates = undo_candidates(fallback, gt)
        if candidates:
            undo.failed = True
            undo.leftover = [a.action_id for a in candidates]
            cleanup.notes.append(f"cannot undo {undo.leftover}: no actuator client configured")
        return undo, None
    try:
        listed = deps.actuator.list_actions(run_id)
        # An action still executing is not a candidate yet (its state is not done): never skip it.
        # Poll until the actuator has closed every row of the incident, up to open_actions_timeout_s.
        polls = int(deps.open_actions_timeout_s // max(deps.open_actions_poll_s, 0.001))
        for _ in range(polls):
            if not any(a.state in OPEN_ACTION_STATES for a in listed):
                break
            deps.sleep(deps.open_actions_poll_s)
            listed = deps.actuator.list_actions(run_id)
        still_open = [a.action_id for a in listed if a.state in OPEN_ACTION_STATES]
        if still_open:
            undo.failed = True
            undo.leftover.extend(still_open)
            cleanup.notes.append(
                f"{OPEN_ACTIONS_NOTE} after {deps.open_actions_timeout_s} s: {still_open} (kept as leftovers)"
            )
        candidates = undo_candidates(listed, gt)
    except Exception as exc:
        undo.failed = True
        candidates = undo_candidates(fallback, gt)
        cleanup.notes.append(
            f"actuator action list unreadable ({type(exc).__name__}: {exc}); undoing the brain's actions"
        )
        log.exception("incident_actuator_list_error", run_id=run_id)
    for a in candidates:
        entry: dict[str, Any] = {
            "action_id": a.action_id,
            "action": a.action,
            "target": a.target,
            "state": a.state,
            "restored": False,
            "error": None,
            "t_start": deps.clock().isoformat(),
            "t_end": None,
        }
        try:
            rb = deps.actuator.rollback(a.action_id)
            entry["restored"] = rb.restored
            entry["error"] = rb.error
            cleanup.notes.append(
                f"undid {a.action} of {a.target} ({a.action_id}, {a.state}) left applied; "
                f"restored={rb.restored}"
            )
            if not rb.restored:
                undo.failed = True
                undo.leftover.append(a.action_id)
        except Exception as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
            undo.failed = True
            undo.leftover.append(a.action_id)
            cleanup.notes.append(f"undo of {a.action} {a.action_id} failed: {entry['error']}")
            log.exception("incident_undo_error", action_id=a.action_id)
        entry["t_end"] = deps.clock().isoformat()
        cleanup.undone_actions.append(entry)
    return undo, listed


def _llm_ref(llm: str | None, llms: LLMsFile | None) -> LLMRef | None:
    if llm is None or llms is None or llm not in llms.providers:
        return None
    p = llms.providers[llm]
    return LLMRef(provider=p.provider, model=p.model)


def _partial_parts(partial: dict[str, Any] | None) -> dict[str, Any]:
    """Typed parts of a brain status body (`{..., "result": {agent, actions, ...}}`); invalid parts
    are dropped."""
    out: dict[str, Any] = {}
    result = (partial or {}).get("result")
    if not isinstance(result, dict):
        return out
    parsers: dict[str, Callable[[Any], Any]] = {
        "agent": lambda v: AgentTrace.model_validate(v) if v else None,
        "actions": lambda v: [ActionRecord.model_validate(x) for x in v or []],
        "policy_checks": lambda v: [PolicyCheck.model_validate(x) for x in v or []],
        "slo_checks": lambda v: [SloCheck.model_validate(x) for x in v or []],
        "rollbacks": lambda v: [RollbackRecord.model_validate(x) for x in v or []],
    }
    for key, parse in parsers.items():
        try:
            out[key] = parse(result.get(key))
        except Exception as exc:
            log.info("brain_partial_unparsable", part=key, error=type(exc).__name__)
    return out


def cleanup_problems(record: IncidentRecord) -> list[str]:
    """Why the stand may not be clean after this record (the matrix halts on any)."""
    problems: list[str] = []
    c = record.cleanup
    if c is None:
        return problems
    failed_undo = [u["action_id"] for u in c.undone_actions if not u.get("restored")]
    if failed_undo:
        problems.append(f"undo failed for {failed_undo}")
    problems.extend(
        n
        for n in c.notes
        if n.startswith(
            (
                "cleanup failed",
                "cannot undo",
                "actuator action list",
                "rollout not settled",
                OPEN_ACTIONS_NOTE,
            )
        )
    )
    if any(e.get("kind") == "error" and e.get("error") == STOP_TIMEOUT_ERROR for e in record.fault_events):
        problems.append("fault keeper did not stop (a re-injection hung)")
    if record.ground_truth is not None and c.healthy_after_s is None:
        problems.append("stand did not return to baseline (health check)")
    return problems


def _unique_run_id(deps: IncidentDeps, experiment_id: str, run_id: str) -> str:
    """Never overwrite: a run id already on disk (two runs within one second) gets a suffix."""
    candidate, n = run_id, 1
    while deps.store.exists(experiment_id, candidate):
        n += 1
        candidate = f"{run_id}-{n}"
    return candidate


def clean_gap_seconds(deps: IncidentDeps) -> int:
    """Minimum clean time between the previous cleanup and an injection: the baseline window
    (ADR-013, 5 min) unless `experiment.yaml: clean_gap_seconds` says otherwise."""
    cfg = deps.experiment_cfg
    return cfg.clean_gap_seconds if cfg.clean_gap_seconds is not None else cfg.baseline_minutes * 60


def last_cleanup_end(cache: BaselineCache, deps: IncidentDeps) -> datetime | None:
    """The latest cleanup end known: persisted in the state registry (any process) or in this one."""
    candidates = [t for t in (cache.dirty_until,) if t is not None]
    persisted = deps.active.last_cleanup()
    if persisted is not None:
        candidates.append(persisted.t_end)
    return max(candidates) if candidates else None


def clean_since(cache: BaselineCache, baseline: Baseline, deps: IncidentDeps) -> tuple[datetime, int]:
    """(start of the clean period, required gap in s): the latest of the last cleanup end persisted in
    the state registry (any process), the last cleanup end in this process and the start of the
    (stability-checked) baseline window.
    The detector's BOCPD history and the localizer window are clamped to it (smoke 06.10.2026: the
    previous run's fault on the same service fell into the "normal" segment and pushed the target
    from #1 to #6)."""
    prev = last_cleanup_end(cache, deps)
    return max(baseline.t_from, prev) if prev is not None else baseline.t_from, clean_gap_seconds(deps)


def settle_targets(target: str, cleanup: Cleanup) -> list[str]:
    """Deployments the cleanup may have rolled: the fault target, every undone action's target and,
    for an undone traffic_limit, the edge proxy (the actuator restarts it)."""
    names = [target]
    for u in cleanup.undone_actions:
        names.append(str(u["target"]))
        if u.get("action") == "traffic_limit":
            names.append(PROXY_DEPLOYMENT)
    return list(dict.fromkeys(names))


NO_GOLDEN = "no golden snapshot: run runner golden-snapshot on a clean stand"


def preflight(deps: IncidentDeps, experiment_id: str, run_id: str, configuration: str = "a") -> None:
    """Refuse (`PreflightError`) unless the stand is clean: no active fault or leftover action on
    record, a golden snapshot (configurations other than (a): their actions change replicas and
    templates, which only a golden state can verify), stand integrity, run id free."""
    active = deps.active.all()
    if active:
        leftovers = {a.run_id: a.leftover_actions for a in active if a.leftover_actions}
        detail = f"; leftover actions not undone: {leftovers}" if leftovers else ""
        raise PreflightError(
            f"active faults on record: {[a.run_id for a in active]}{detail} (run `runner cleanup`)"
        )
    if configuration != "a" and deps.golden_present is not None and not deps.golden_present():
        raise PreflightError(NO_GOLDEN)
    if deps.integrity is not None:
        problems = deps.integrity()
        if problems:
            raise PreflightError("stand integrity: " + "; ".join(problems))
    if deps.store.exists(experiment_id, run_id):
        raise PreflightError(f"run id {run_id} already has a record in {experiment_id}")


def run_incident(  # noqa: PLR0912, PLR0915  linear state machine; splitting it would hide the flow
    scenario: Scenario,
    fault: Fault,
    deps: IncidentDeps,
    *,
    experiment_id: str,
    configuration: Configuration,
    seed: int,
    seq: int,
    llm: str | None = None,
    mode: str = "auto",
    brain: BrainClient | None = None,
    baseline_cache: BaselineCache | None = None,
    run_id: str | None = None,
    progress: Progress | None = None,
    run_meta: dict[str, Any] | None = None,
) -> IncidentRecord:
    """One complete incident of any configuration; writes and returns its record.

    Raises `PreflightError` (no record, nothing injected) when the stand is not clean.
    (a): localize, observe `observe_seconds`, no action. Others: after the ranking the keeper freezes
    its pod set (ADR-023) and the brain remediates; the result is merged into the record. (b) has no
    localizer, so it also skips the 60 s post-detection wait that ends the localizer window: its
    remediation starts right after detection (`config_snapshot["run"]["post_detection_wait_s"]`).
    `run_id` may be given up front (runner API); otherwise it is generated (with a suffix if taken).
    `run_meta` is merged into `config_snapshot["run"]` (matrix block position, invocation).
    Progress events: baseline, injected, detecting, detected, ranked, remediating, cleanup,
    record_written, and `failed` last (after the record) when the outcome is not completed.
    """
    if configuration != "a" and brain is None:
        raise ValueError(f"configuration {configuration} needs a brain client")
    if configuration in ("a", "g"):
        llm = None
    run_mode = effective_mode(configuration, mode)
    t_created = deps.clock()
    if run_id is None:
        run_id = _unique_run_id(
            deps, experiment_id, new_run_id(t_created, scenario.id, configuration, llm, seq)
        )
    if deps.lease is not None:  # before the preflight: no other runner may act on the cluster
        from rcagent_runner.lease import LeaseError  # noqa: PLC0415  (kubernetes import only when used)

        try:
            deps.lease.acquire(run_id)
        except LeaseError as exc:
            raise PreflightError(f"run lease: {exc}") from exc
    preflight(deps, experiment_id, run_id, configuration)

    notes: list[str] = []
    timings: dict[str, datetime] = {}
    baseline: Baseline | None = None
    detection: Detection | None = None
    ranking: Ranking | None = None
    revisions: dict[str, int] | None = None
    result: RemediateResult | None = None
    partial: dict[str, Any] = {}
    outcome = Outcome(status="error", reason="not started")
    cleanup = Cleanup()
    cache = baseline_cache or BaselineCache()
    injected = False
    attempted = False  # inject() was called: clean up even when it failed half-way
    interrupted: BaseException | None = None
    keeper: FaultKeeper | None = None
    state: ActiveFault | None = None
    remediated = False

    log.info("incident_start", run_id=run_id, scenario=scenario.id, configuration=configuration, llm=llm)
    try:
        # 1. clean gap first, then the baseline: its window starts >= last cleanup end + 30 s settle
        #    (smoke2 06.10.2026: a window overlapping the previous verification tail gave 8315 ms),
        #    and a cached baseline from before the last cleanup is never reused
        _emit(progress, "baseline")
        prev_cleanup = last_cleanup_end(cache, deps)
        not_before = (
            ceil_second(prev_cleanup + timedelta(seconds=BASELINE_SETTLE_S))
            if prev_cleanup is not None
            else None
        )
        baseline = cache.get(deps, not_before=not_before)
        notes.extend(cache.notes)
        timings["t_baseline_from"] = baseline.t_from
        timings["t_baseline_to"] = baseline.t_to

        # 1b. never inject earlier than `clean_gap` after the last cleanup; the detector / localizer
        #     history is clamped to the clean period (never the previous incident)
        t_clean_since, gap = clean_since(cache, baseline, deps)
        timings["t_clean_since"] = t_clean_since
        gap_from = prev_cleanup if prev_cleanup is not None else t_clean_since
        wait_s = (gap_from + timedelta(seconds=gap) - deps.clock()).total_seconds()
        if wait_s > 0:
            log.info(
                "incident_waiting_for_clean_gap", seconds=round(wait_s), clean_since=t_clean_since.isoformat()
            )
            notes.append(f"waited {wait_s:.0f} s for the {gap} s clean gap after the previous cleanup")
            deps.sleep(wait_s)

        # 2. revision snapshot (observable change data for the brain), right before injection
        if deps.revisions is not None:
            try:
                revisions = deps.revisions()
            except Exception as exc:
                notes.append(f"revision snapshot failed: {type(exc).__name__}: {exc}")
                log.exception("incident_revisions_error", run_id=run_id)

        # 3. inject (the keeper takes its pod reference before the fault lands, ADR-007)
        keeper = FaultKeeper(
            fault, deps.pods, scenario.target, poll_seconds=deps.keeper_poll_seconds, sleep=deps.sleep
        )
        keeper.start()
        # on record BEFORE the injection: a crash inside inject() still leaves the run for cleanup
        state = ActiveFault(run_id=run_id, scenario=scenario, t_inject=deps.clock(), phase="injecting")
        deps.active.save(state)
        attempted = True
        gt = fault.inject(run_id)
        injected = True
        state = ActiveFault(
            run_id=run_id,
            scenario=scenario,
            t_inject=gt.t_inject,
            revision_before=gt.deployment_revision_before,
            phase="injected",
        )
        if gt.chaos_object:
            state.chaos_kind, state.chaos_name = gt.chaos_object.split("/", 1)
        if isinstance(fault, BadDeployFault):
            state.previous_env = fault.previous
        deps.active.save(state)
        keeper.arm()
        _emit(progress, "injected", t_inject=gt.t_inject.isoformat(), fault_type=scenario.fault_type)

        # 4. detect
        _emit(progress, "detecting")
        detector = deps.detector_factory(deps.builder, deps.detector_cfg, baseline)
        if hasattr(detector, "history_start"):
            detector.history_start = t_clean_since  # BOCPD history never reaches the previous incident
        deadline = gt.t_inject + timedelta(seconds=deps.detector_cfg.t_max_detect_seconds)
        det = detector.wait_for_incident(gt.t_inject, deadline)
        detection = det
        log.info("incident_detection", run_id=run_id, trigger=det.trigger, latency_s=det.latency_s)
        _emit(progress, "detected", trigger=det.trigger, latency_s=det.latency_s)

        # 5. localize (window ends 60 s after detection so the anomaly is well represented);
        #    (b) has no localizer (ARCHITECTURE.md §5: step 3 skipped), so no wait either
        if det.trigger == "timeout":
            notes.append("detector timed out; no ranking")
        elif configuration != "b":
            t_end = det.t_detect + timedelta(seconds=POST_DETECTION_WAIT_S)
            wait_s = (t_end - deps.clock()).total_seconds()
            if wait_s > 0:
                deps.sleep(wait_s)
            # the localizer's "normal" segment never reaches back into the previous incident
            t_start = max(det.t_detect - timedelta(minutes=deps.detector_cfg.window_minutes), t_clean_since)
            matrix = deps.builder.build(t_start, t_end, deps.detector_cfg.step_seconds)
            split_at = det.t_change_estimate or det.t_detect
            ranking = deps.localizer.rank(matrix, index_at(matrix, split_at))
            timings["t_ranked"] = deps.clock()
            top3 = [r.service for r in ranking.ranks[:3]]
            log.info("incident_ranking", run_id=run_id, top3=top3)
            _emit(progress, "ranked", top3=top3)

        # 6. configuration (a): observe, no action; others: remediation by the brain
        if configuration == "a":
            if deps.experiment_cfg.observe_seconds > 0:
                deps.sleep(deps.experiment_cfg.observe_seconds)
            outcome = Outcome(status="completed", recovered=None, reason=None)
        elif det.trigger == "timeout":
            # Not detected = not handled by the method: not recovered ((v) records only: None).
            outcome = Outcome(
                status="completed",
                recovered=None if run_mode == "dry-run" else False,
                reason="detector timed out; no remediation",
            )
        else:
            assert brain is not None and run_mode is not None  # noqa: S101 - checked above
            if not isinstance(fault, BadDeployFault):  # bad_deploy is not keeper-managed
                keeper.freeze()
                timings["t_frozen"] = deps.clock()
            req = remediation_request(
                run_id=run_id,
                configuration=configuration,
                llm=llm,
                mode=run_mode,
                baseline=baseline,
                detection=det,
                ranking=ranking,
                t_inject=gt.t_inject,
                revisions=revisions,
                deps=deps,
            )
            _emit(
                progress, "remediating", configuration=configuration, llm=llm, mode=run_mode, brain=brain.name
            )
            timings["t_remediation_start"] = deps.clock()
            remediated = True
            try:
                result = brain.remediate(req)
            except BrainError as exc:
                partial = _partial_parts(exc.partial)
                raise
            finally:
                timings["t_remediation_end"] = deps.clock()
            outcome = result.outcome
            log.info(
                "incident_remediated",
                run_id=run_id,
                status=outcome.status,
                recovered=outcome.recovered,
                escalation=outcome.escalation_reason,
            )
    except BaselineRejectedError as exc:  # nothing injected: refuse like a failed preflight, no record
        raise PreflightError(f"baseline rejected: {exc}") from exc
    except Exception as exc:
        log.exception("incident_error", run_id=run_id)
        outcome = Outcome(status="error", reason=f"{type(exc).__name__}: {exc}")
    except KeyboardInterrupt as exc:  # Ctrl-C, or SIGTERM turned into it by the CLI
        log.warning("incident_interrupted", run_id=run_id)
        interrupted = exc
        outcome = Outcome(status="aborted", reason="interrupted")
    finally:
        # 7. cleanup: undo actions left applied, remove the fault, restart, health
        _emit(progress, "cleanup")
        cleanup.t_start = deps.clock()
        timings["t_cleanup_start"] = cleanup.t_start
        if keeper is not None:
            keeper.stop()
        brain_actions = result.actions if result is not None else partial.get("actions", [])
        undo, listed = Undo(), None
        if remediated:
            undo, listed = undo_left_actions(run_id, brain_actions, fault_ground_truth(fault), deps, cleanup)
        if result is None and remediated:
            # The brain failed or timed out: what the actuator applied is still part of the record.
            if listed is not None:
                partial["actions"] = listed
                notes.append(
                    f"brain gave no result: {len(listed)} action(s) taken from the actuator's audit list"
                )
            elif partial:
                notes.append("brain gave no result: actions taken from the brain's last persisted state")
        if attempted:
            try:
                fault.cleanup()
                if isinstance(fault, BadDeployFault) and fault.cleanup_noop:
                    cleanup.notes.append("bad_deploy env already restored (agent rollback); no patch")
                if undo.leftover and state is None:  # defensive: the entry is saved before inject()
                    state = ActiveFault(run_id=run_id, scenario=scenario, t_inject=deps.clock())
                if undo.leftover and state is not None:
                    # The fault is gone, actions are not: keep the run on record so the preflight
                    # refuses and `runner cleanup` retries the undo.
                    state.chaos_kind = state.chaos_name = None
                    state.previous_env = {}
                    state.leftover_actions = list(undo.leftover)
                    deps.active.save(state)
                    cleanup.notes.append(f"leftover actions kept on record: {undo.leftover}")
                else:
                    deps.active.remove(run_id)
            except Exception as exc:
                cleanup.notes.append(f"cleanup failed: {type(exc).__name__}: {exc}")
                log.exception("incident_cleanup_error", run_id=run_id)
            in_place = in_place_restarts(keeper.events) if keeper is not None else 0
            if in_place and deps.restart_target is not None:
                # Fresh pods reset kubelet's CrashLoopBackOff, which otherwise delays recovery by
                # up to 300 s per restart streak (ADR-018).
                try:
                    deps.restart_target(scenario.target)
                    cleanup.notes.append(
                        f"rollout restart of {scenario.target} after {in_place} in-place restarts"
                    )
                except Exception as exc:
                    cleanup.notes.append(f"rollout restart failed: {type(exc).__name__}: {exc}")
                    log.exception("incident_restart_error", run_id=run_id)
        healthy = True
        if attempted and deps.wait_settled is not None:
            # every deployment the cleanup touched must be fully rolled out with no pod terminating
            # before the first health check (ADR-018 rollout restart, undo, bad_deploy env restore)
            for name in settle_targets(scenario.target, cleanup):
                try:
                    deps.wait_settled(name)
                except Exception as exc:
                    cleanup.notes.append(f"rollout not settled: {name}: {type(exc).__name__}: {exc}")
                    log.exception("incident_settle_error", run_id=run_id, deployment=name)
        if baseline is not None and injected:
            healthy = False
            try:
                health = deps.health_fn(deps.builder, baseline, deps.experiment_cfg.health)
                cleanup.healthy_after_s = health.elapsed_s if health.healthy else None
                healthy = health.healthy
                if not health.healthy:
                    cleanup.notes.append("stand did not return to baseline within the health timeout")
            except Exception as exc:
                cleanup.notes.append(f"health check failed: {type(exc).__name__}: {exc}")
                log.exception("incident_health_error", run_id=run_id)
        cleanup.t_end = deps.clock()
        timings["t_cleanup_end"] = cleanup.t_end
        if attempted:  # nothing was injected: the stand was not disturbed
            cache.mark_dirty(cleanup.t_end, healthy=healthy and not undo.failed)
            try:
                deps.active.save_last_cleanup(cleanup.t_end, healthy and not undo.failed, run_id)
            except Exception as exc:
                cleanup.notes.append(f"last-cleanup state not saved: {type(exc).__name__}: {exc}")

    snapshot: dict[str, Any] = dict(deps.config_snapshot)
    if configuration != "a":  # (a) records keep the Stage 2 snapshot unchanged
        snapshot["run"] = {
            "configuration": configuration,
            "llm": llm,
            "mode": run_mode,
            "brain": brain.name if brain is not None else None,
            "post_detection_wait_s": 0 if configuration == "b" else POST_DETECTION_WAIT_S,
            "clean_gap_s": clean_gap_seconds(deps),
            **(run_meta or {}),
        }
        snapshot = run_config_snapshot(snapshot, configuration, llm, deps.policy, deps.llms)
    elif run_meta:
        snapshot["run"] = {
            "configuration": "a",
            "llm": None,
            "clean_gap_s": clean_gap_seconds(deps),
            **run_meta,
        }
    if result is not None:
        snapshot.update(result.config)  # "brain", "policy" (top level: E_C reads it), "llm"
        notes.extend(result.notes)
    if configuration != "a" and isinstance(snapshot.get("brain"), dict):
        snapshot["brain"] = {**snapshot["brain"], "slo_window": getattr(deps.builder, "slo_window", None)}
    if configuration != "a":  # (a) keeps its Stage 2 snapshot; its digest is computed on demand
        snapshot["config_digest"] = config_digest(snapshot)
    record = IncidentRecord(
        run_id=run_id,
        experiment_id=experiment_id,
        configuration=configuration,
        seed=seed,
        seq=seq,
        t_created=t_created,
        scenario=scenario,
        versions=versions(),
        load=deps.experiment_cfg.load,
        config_snapshot=snapshot,
        baseline=baseline,
        ground_truth=fault_ground_truth(fault),
        detection=detection,
        ranking=ranking,
        fault_events=[e.as_dict() for e in keeper.events] if keeper else [],
        revisions_at_start=revisions,
        timings=timings,
        llm=(result.llm if result is not None else None) or _llm_ref(llm, deps.llms),
        mode=result.mode if result is not None else run_mode,
        agent=result.agent if result is not None else partial.get("agent"),
        policy_checks=result.policy_checks if result is not None else partial.get("policy_checks", []),
        actions=result.actions if result is not None else partial.get("actions", []),
        slo_checks=result.slo_checks if result is not None else partial.get("slo_checks", []),
        rollbacks=result.rollbacks if result is not None else partial.get("rollbacks", []),
        outcome=outcome,
        cleanup=cleanup,
        notes=notes,
    )
    path = deps.store.write(record)
    log.info("incident_recorded", run_id=run_id, path=str(path), status=outcome.status)
    _emit(progress, "record_written", path=str(path), status=outcome.status)
    if outcome.status != "completed":
        _emit(progress, "failed", status=outcome.status, reason=outcome.reason or outcome.escalation_reason)
    if interrupted is not None:
        raise interrupted  # the record (aborted, "interrupted", partial data) is written first
    return record


def fault_ground_truth(fault: Fault) -> GroundTruth | None:
    """Ground truth as produced by inject(); None when injection never happened."""
    return fault.last_ground_truth
