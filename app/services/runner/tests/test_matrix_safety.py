"""Safety rails before an unattended matrix: code version, signals, local lock, injection state,
open actions at cleanup, calibration choice, config digest, actuator readiness (fakes only)."""

from __future__ import annotations

import json
import os
import signal
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from rcagent_core.schemas import GroundTruth, IncidentRecord
from rcagent_core.store import RunStore
from rcagent_runner import cli, incident
from rcagent_runner.actuator import actuator_ready_problems
from rcagent_runner.baseline import baseline_p99_limit
from rcagent_runner.brain_client import FakeBrainClient
from rcagent_runner.incident import (
    PreflightError,
    cleanup_problems,
    code_version,
    config_digest,
    run_incident,
)
from rcagent_runner.state import ActiveFaultStore, RunnerLock, RunnerLockedError
from rcagent_runner.testing import (
    SCENARIO,
    T0,
    Clock,
    FakeActuator,
    FakeFault,
    action,
    make_deps,
    result_with,
)

# ---------------------------------------------------------------- code version (C1)


def test_code_version_prefers_env_then_stamp_file_then_git(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(incident, "APP_DIR", tmp_path)
    monkeypatch.setenv("GIT_COMMIT", "abc1234")
    monkeypatch.setenv("GIT_DIRTY", "true")
    assert code_version() == ("abc1234", True, "env")
    monkeypatch.delenv("GIT_COMMIT")
    (tmp_path / ".git-commit").write_text(json.dumps({"commit": "def5678", "dirty": False}))
    assert code_version() == ("def5678", False, ".git-commit")
    (tmp_path / ".git-commit").unlink()
    monkeypatch.setattr(incident, "_git", lambda *a: None)  # no git (the server)
    assert code_version() == (None, None, "git")
    v = incident.versions()
    assert v.git_commit is None and v.git_dirty is None


# ---------------------------------------------------------------- signals (C2)


def test_second_signal_is_ignored_while_the_cleanup_runs() -> None:
    handler = cli._one_shot_handler([])
    with pytest.raises(KeyboardInterrupt):
        handler(signal.SIGTERM, None)
    handler(signal.SIGTERM, None)  # ignored: no exception
    handler(signal.SIGINT, None)


# ---------------------------------------------------------------- local lock (e)


def test_runner_lock_is_exclusive(tmp_path: Path) -> None:
    a, b = RunnerLock(tmp_path), RunnerLock(tmp_path)
    a.acquire("matrix --experiment x")
    with pytest.raises(RunnerLockedError, match=f"pid={os.getpid()} matrix --experiment x"):
        b.acquire("run y")
    assert ActiveFaultStore(tmp_path).all() == []  # the lock file is never read as a fault
    a.release()
    b.acquire("run y")
    b.release()


# ---------------------------------------------------------------- injection state (f)


class RecordingFault(FakeFault):
    def __init__(self, store: ActiveFaultStore, fail: bool = False) -> None:
        super().__init__(fail_inject=fail)
        self.store = store
        self.seen: list[str] = []

    def inject(self, run_id: str) -> GroundTruth:
        self.seen = [a.phase for a in self.store.all() if a.run_id == run_id]
        return super().inject(run_id)


def test_active_fault_is_on_record_before_inject(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, Clock())
    fault = RecordingFault(deps.active)
    rec = run_incident(SCENARIO, fault, deps, experiment_id="u", configuration="a", seed=1, seq=1)
    assert fault.seen == ["injecting"]
    assert deps.active.all() == [] and rec.outcome.status == "completed"


def test_failed_inject_is_cleaned_up_from_the_injecting_state(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, Clock())
    fault = RecordingFault(deps.active, fail=True)
    rec = run_incident(SCENARIO, fault, deps, experiment_id="u", configuration="a", seed=1, seq=1)
    assert fault.seen == ["injecting"] and fault.cleaned
    assert rec.outcome.status == "error" and deps.active.all() == []


# ---------------------------------------------------------------- open actions at cleanup (c)


class SlowActuator(FakeActuator):
    """`executing` for the first `open_polls` list calls, then `done`."""

    def __init__(self, open_polls: int) -> None:
        super().__init__([action("act-1", "scale_up", state="executing")])
        self.open_polls = open_polls

    def list_actions(self, incident_id: str) -> list[Any]:
        if len(self.listed) >= self.open_polls:
            self.actions = [action("act-1", "scale_up", state="done")]
        return super().list_actions(incident_id)


def _brain_run(tmp_path: Path, actuator: FakeActuator) -> tuple[IncidentRecord, Any]:
    deps = make_deps(tmp_path, Clock(), actuator=actuator, open_actions_timeout_s=60, open_actions_poll_s=5)
    brain = FakeBrainClient(lambda req: result_with(req, [action("act-1", "scale_up")]))
    rec = run_incident(
        SCENARIO,
        FakeFault(),
        deps,
        experiment_id="u",
        configuration="full",
        seed=1,
        seq=1,
        llm="fake",
        brain=brain,
    )
    return rec, deps


def test_cleanup_waits_for_an_executing_action_then_undoes_it(tmp_path: Path) -> None:
    act = SlowActuator(open_polls=3)
    rec, _ = _brain_run(tmp_path, act)
    assert len(act.listed) == 4 and act.calls == ["act-1"]
    assert cleanup_problems(rec) == []


def test_an_action_still_open_after_the_timeout_is_a_leftover_and_halts(tmp_path: Path) -> None:
    act = SlowActuator(open_polls=10_000)
    rec, deps = _brain_run(tmp_path, act)
    assert act.calls == []  # never undone while executing
    assert any("actions still open" in p for p in cleanup_problems(rec))
    assert deps.active.all()[0].leftover_actions == ["act-1"]  # the preflight refuses the next run


# ---------------------------------------------------------------- calibration choice (i)


def test_baseline_limit_uses_the_newest_calibration_by_t_start(tmp_path: Path) -> None:
    def cal(name: str, t: str, p99: float) -> None:
        (tmp_path / name).write_text(json.dumps({"t_start": t, "baseline_p99_ms": p99}))

    cal("detector-calibration-adr020-45s-x.json", "2026-10-05T10:00:00+00:00", 40.0)  # sorts last by name
    cal("detector-calibration-20261007T080000Z.json", "2026-10-07T08:00:00+00:00", 28.5)
    limit, source = baseline_p99_limit(tmp_path, 200.0, 2.0)
    assert limit == 57.0 and "20261007T080000Z" in source


# ---------------------------------------------------------------- timestamps (g)


def test_naive_timestamps_are_read_as_utc() -> None:
    naive = datetime.fromisoformat("2026-10-01T12:00:00")
    gt = GroundTruth(fault_type="cpu_stress", target="cartservice", t_inject=naive)
    assert gt.t_inject.tzinfo is not None and gt.t_inject == datetime.fromisoformat(
        "2026-10-01T12:00:00+00:00"
    )


# ---------------------------------------------------------------- store durability (h)


def test_store_write_is_atomic_and_never_overwrites(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, Clock())
    rec = run_incident(SCENARIO, FakeFault(), deps, experiment_id="u", configuration="a", seed=1, seq=1)
    store = RunStore(tmp_path)
    with pytest.raises(FileExistsError):
        store.write(rec)
    assert [p.name for p in (tmp_path / "raw" / "u").iterdir() if p.name.startswith(".tmp-")] == []


# ---------------------------------------------------------------- config digest, lease preflight (5, C3)


def test_config_digest_ignores_run_metadata_but_not_the_policy(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, Clock())
    brain = FakeBrainClient(lambda req: result_with(req, []))
    rec = run_incident(
        SCENARIO,
        FakeFault(),
        deps,
        experiment_id="u",
        configuration="full",
        seed=1,
        seq=1,
        llm="claude",
        brain=brain,
        run_meta={"invocation": "x"},
    )
    snap = rec.config_snapshot
    assert snap["config_digest"] == config_digest(snap)
    assert snap["llm"]["name"] == "claude"
    assert config_digest({**snap, "run": {"invocation": "y"}}) == snap["config_digest"]
    changed = {**snap, "policy": {**snap["policy"], "n_max": 9}}
    assert config_digest(changed) != snap["config_digest"]
    assert cli.config_changes(deps, [rec]) == []
    deps.config_snapshot = {**deps.config_snapshot, "experiment": {"other": True}}
    assert cli.config_changes(deps, [rec]) == [rec.run_id]


def test_a_foreign_lease_refuses_before_the_preflight(tmp_path: Path) -> None:
    from rcagent_runner.lease import LeaseHeldError  # noqa: PLC0415

    class Held:
        def acquire(self, run_id: str = "") -> None:
            raise LeaseHeldError("run lease held by server:1:r")

    deps = make_deps(tmp_path, Clock(), lease=Held())
    fault = FakeFault()
    with pytest.raises(PreflightError, match="run lease"):
        run_incident(SCENARIO, fault, deps, experiment_id="u", configuration="a", seed=1, seq=1)
    assert fault.last_ground_truth is None and deps.active.all() == []


# ---------------------------------------------------------------- actuator readiness (b, 5)


def test_actuator_ready_problems() -> None:
    ok = {"status": "ok", "open_actions": 0, "kill_switch": {"enabled": False}, "policy_digest": "d" * 64}
    assert actuator_ready_problems(ok, "d" * 64) == []
    bad = {
        **ok,
        "open_actions": 2,
        "kill_switch": {"enabled": True, "reason": "x"},
        "policy_digest": "e" * 64,
    }
    problems = actuator_ready_problems(bad, "d" * 64)
    assert len(problems) == 3 and any("restart the actuator" in p for p in problems)


def test_t0_is_aware() -> None:
    assert T0.tzinfo is not None and (T0 + timedelta(seconds=1)).tzinfo is not None
