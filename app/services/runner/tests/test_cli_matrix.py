"""`runner matrix`: plan, resume of completed pairs, halt on an aborted run (fakes, no cluster)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from rcagent_brain.models import RemediateRequest, RemediateResult
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import Outcome
from rcagent_core.settings import Settings
from rcagent_core.store import RunStore
from rcagent_runner import cli
from rcagent_runner.brain_client import FakeBrainClient
from rcagent_runner.scenarios import load_scenarios
from rcagent_runner.state import ActiveFaultStore
from rcagent_runner.testing import CONFIGS, Clock, FakeFault, make_deps, result_with

SCENARIOS = [s for s in load_scenarios(CONFIGS / "scenarios.yaml") if s.fault_type == "cpu_stress"][:2]


@pytest.fixture
def stand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    settings = Settings(CONFIGS_DIR=str(CONFIGS), RESULTS_DIR=str(tmp_path))  # type: ignore[call-arg]
    chaos = SimpleNamespace(cleanup_all=lambda **k: 0, list_active=lambda: [])
    rt = SimpleNamespace(
        settings=settings, scenarios=SCENARIOS, fault_ctx=None, active=ActiveFaultStore(tmp_path), chaos=chaos
    )
    state: dict[str, Any] = {"aborted_left": 1, "brain_calls": 0, "clock": Clock()}

    def respond(req: RemediateRequest) -> RemediateResult:
        state["brain_calls"] += 1
        if state["aborted_left"]:
            state["aborted_left"] -= 1
            return result_with(
                req, outcome=Outcome(status="aborted", escalated=True, escalation_reason="budget")
            )
        return result_with(req, [])

    # CliRunner closes its captured stderr after each invoke; logging configured inside would keep it
    monkeypatch.setattr(cli, "configure_logging", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_LOCK", None)  # each test takes the local lock in its own results dir
    monkeypatch.setenv("GIT_COMMIT", "abc1234")  # a clean, known code version
    monkeypatch.setenv("GIT_DIRTY", "0")
    state["health"] = {
        "status": "ok",
        "open_actions": 0,
        "kill_switch": {"enabled": False},
        "policy_digest": PolicyConfig.load(CONFIGS / "policy.yaml").digest(),
        "version": "0.1.0",
    }
    monkeypatch.setattr(cli, "runner_actuator", lambda: SimpleNamespace(health_info=lambda: state["health"]))
    monkeypatch.setattr(cli, "runtime", lambda: rt)
    monkeypatch.setattr(cli, "actuator_client", lambda: SimpleNamespace(rollback=None))
    monkeypatch.setattr(cli, "incident_deps", lambda rt_, actuator=None: make_deps(tmp_path, state["clock"]))
    monkeypatch.setattr(cli, "make_brain", lambda rt_, kind, actuator=None: FakeBrainClient(respond))
    monkeypatch.setattr(cli, "build_fault", lambda sc, ctx: FakeFault(sc))
    state["store"] = RunStore(tmp_path)
    return state


def invoke(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["matrix", "--experiment", "m", "--pause-s", "0", *args])


def test_plan_only_prints_the_size(stand: dict[str, Any]) -> None:
    res = invoke("--configurations", "a,b,v,g,full", "--llms", "claude,gemini", "--runs", "3", "--plan-only")
    assert res.exit_code == 0, res.output
    assert "= 48 incidents" in res.output  # 2 scenarios x 3 seq x (2 + 3 x 2)
    assert stand["brain_calls"] == 0


def test_plan_only_defaults_to_runs_per_fault_of_the_config(stand: dict[str, Any]) -> None:
    res = invoke("--configurations", "a,b,v,g,full", "--llms", "claude,gemini", "--plan-only")
    assert res.exit_code == 0, res.output
    # experiment.yaml: runs_per_fault 10; 2 cpu_stress targets → 5 + 5 blocks x (2 + 3 x 2) variants
    assert "10 runs per fault type" in res.output and "= 80 incidents" in res.output
    explicit = invoke("--configurations", "a", "--runs", "2", "--plan-only")
    assert "2 seq" in explicit.output and "= 4 incidents" in explicit.output  # --runs overrides the default


def test_matrix_halts_on_aborted_and_resumes(stand: dict[str, Any]) -> None:
    res = invoke("--configurations", "a,full", "--llms", "fake", "--runs", "1", "--seed", "3")
    assert res.exit_code == 3, res.output
    assert "HALT" in res.output and "budget" in res.output
    first = list(stand["store"].iter_records("m"))
    assert [r.outcome.status for r in first].count("aborted") == 1
    full_before = [r for r in first if r.configuration == "full"]
    assert len(full_before) == 1  # halted right after the first (full) run

    res = invoke("--configurations", "a,full", "--llms", "fake", "--runs", "1", "--seed", "3")
    assert res.exit_code == 0, res.output
    recs = list(stand["store"].iter_records("m"))
    completed = {(r.scenario.id, r.configuration, r.seq) for r in recs if r.outcome.status == "completed"}
    assert len(completed) == 4  # 2 scenarios x (a, full-fake); the aborted pair was re-run
    # pairs completed in the first invocation were skipped, not repeated
    assert len([r for r in recs if r.configuration == "a"]) == len(
        {(r.scenario.id, r.seq) for r in recs if r.configuration == "a"}
    )
    assert "skipped (already on disk)" in res.output


def test_matrix_halts_when_cleanup_leaves_the_stand_dirty(
    stand: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rcagent_runner.baseline import HealthResult  # noqa: PLC0415

    stand["aborted_left"] = 0
    monkeypatch.setattr(
        cli,
        "incident_deps",
        lambda rt_, actuator=None: make_deps(
            tmp_path, stand["clock"], health_fn=lambda b, base, cfg: HealthResult(False, 300.0, [])
        ),
    )
    res = invoke("--configurations", "a", "--runs", "1")
    assert res.exit_code == 3, res.output
    assert "did not restore the stand" in res.output and "health check" in res.output
    (rec,) = list(stand["store"].iter_records("m"))
    assert rec.config_snapshot["run"]["block_position"] == 0 and "invocation" in rec.config_snapshot["run"]


def test_matrix_halts_on_a_dirty_stand_before_injecting(
    stand: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cli,
        "incident_deps",
        lambda rt_, actuator=None: make_deps(tmp_path, stand["clock"], integrity=lambda: ["proxy limited"]),
    )
    res = invoke("--configurations", "a", "--runs", "1")
    assert res.exit_code == 3 and "stand not clean" in res.output and "proxy limited" in res.output
    assert list(stand["store"].iter_records("m")) == []


def test_matrix_refuses_without_a_golden_snapshot(
    stand: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cli,
        "incident_deps",
        lambda rt_, actuator=None: make_deps(tmp_path, stand["clock"], golden_present=lambda: False),
    )
    res = invoke("--configurations", "a,full", "--llms", "fake", "--runs", "1")
    assert res.exit_code == 3 and "no golden snapshot: run runner golden-snapshot" in res.output
    assert list(stand["store"].iter_records("m")) == [] and stand["brain_calls"] == 0


def test_llm_check_prints_one_line_on_provider_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from rcagent_core.llm.base import LLMError  # noqa: PLC0415

    def failing(name: str, llms: Any, env: Any) -> Any:
        raise LLMError("gemini: 429 RESOURCE_EXHAUSTED\n  quota exceeded for this project")

    monkeypatch.setenv("CONFIGS_DIR", str(CONFIGS))
    monkeypatch.setattr(cli, "configure_logging", lambda *a, **k: None)
    monkeypatch.setattr(cli, "make_adapter", failing)
    res = CliRunner().invoke(cli.app, ["llm-check", "--llm", "gemini"])
    assert res.exit_code == 1
    (line,) = res.output.strip().splitlines()
    assert line.startswith("gemini (google/")
    assert line.endswith("FAILED: LLMError: gemini: 429 RESOURCE_EXHAUSTED quota exceeded for this project")
    assert "Traceback" not in res.output


def test_matrix_refuses_a_dirty_or_unknown_code_version(
    stand: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_DIRTY", "1")
    res = invoke("--configurations", "a", "--runs", "1")
    assert res.exit_code == 2 and "is dirty" in res.output and "--allow-dirty" in res.output
    res = invoke("--configurations", "a", "--runs", "1", "--allow-dirty")
    assert res.exit_code == 0, res.output
    rec = next(iter(stand["store"].iter_records("m")))
    assert rec.versions.git_commit == "abc1234" and rec.versions.git_dirty is True
    assert rec.config_snapshot["run"]["matrix_args"]["allow_dirty"] is True


def test_matrix_refuses_while_another_runner_holds_the_local_lock(
    stand: dict[str, Any], tmp_path: Path
) -> None:
    from rcagent_runner.state import RunnerLock  # noqa: PLC0415

    other = RunnerLock(tmp_path)
    other.acquire("matrix --experiment other")
    try:
        res = invoke("--configurations", "a", "--runs", "1")
        assert res.exit_code == 2 and "another runner holds" in res.output
    finally:
        other.release()


def test_matrix_refuses_when_an_llm_fails_its_preflight(
    stand: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def probe(name: str, llms: Any, charge: bool = True) -> tuple[bool, str, dict[str, Any]]:
        calls.append(name)
        if name == "gemini":
            return False, "gemini (google/x) FAILED: LLMError: 402 payment required", {}
        return True, f"{name} ok", {"llm": name}

    monkeypatch.setattr(cli, "llm_probe", probe)
    res = invoke("--configurations", "a,full", "--llms", "claude,gemini,fake", "--runs", "1")
    assert res.exit_code == 2 and "402" in res.output and "--llms claude,fake" in res.output
    assert calls == ["claude", "gemini"]  # fake is never probed
    assert stand["brain_calls"] == 0 and list(stand["store"].iter_records("m")) == []


def test_matrix_refuses_an_actuator_that_is_not_ready(stand: dict[str, Any]) -> None:
    stand["health"]["kill_switch"] = {"enabled": True, "reason": "operator"}
    res = invoke("--configurations", "a,full", "--llms", "fake", "--runs", "1")
    assert res.exit_code == 2 and "kill switch" in res.output
    stand["health"]["kill_switch"] = {"enabled": False}
    stand["health"]["policy_digest"] = "0" * 64
    res = invoke("--configurations", "a,full", "--llms", "fake", "--runs", "1")
    assert res.exit_code == 2 and "restart the actuator" in res.output
    assert stand["brain_calls"] == 0


def test_matrix_circuit_breaker_halts_after_three_infra_errors(
    stand: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from rcagent_runner.testing import result_with  # noqa: PLC0415

    def broken(req: RemediateRequest) -> RemediateResult:
        stand["brain_calls"] += 1
        return result_with(
            req, outcome=Outcome(status="error", escalated=True, escalation_reason="llm_unavailable")
        )

    monkeypatch.setattr(cli, "make_brain", lambda rt_, kind, actuator=None: FakeBrainClient(broken))
    res = invoke("--configurations", "full", "--llms", "fake", "--runs", "2")
    assert res.exit_code == 3 and "3 consecutive runs ended in error" in res.output, res.output
    assert stand["brain_calls"] == 3


def test_matrix_halts_at_once_on_an_llm_daily_quota(
    stand: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from rcagent_runner.testing import result_with  # noqa: PLC0415

    def quota(req: RemediateRequest) -> RemediateResult:
        stand["brain_calls"] += 1
        res = result_with(
            req, outcome=Outcome(status="error", escalated=True, escalation_reason="llm_unavailable")
        )
        assert res.agent is not None
        res.agent.abstain_reason = (
            "llm unavailable: LLMUnavailable: gemini daily quota exhausted: "
            "GenerateRequestsPerDayPerProjectPerModel-FreeTier=20"
        )
        return res

    monkeypatch.setattr(cli, "make_brain", lambda rt_, kind, actuator=None: FakeBrainClient(quota))
    res = invoke("--configurations", "full", "--llms", "fake", "--runs", "2")
    assert res.exit_code == 3 and "daily quota is exhausted" in res.output, res.output
    assert stand["brain_calls"] == 1  # not the circuit breaker's three


def test_matrix_refuses_to_resume_after_a_config_change(
    stand: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stand["aborted_left"] = 0
    res = invoke("--configurations", "full", "--llms", "fake", "--runs", "1")
    assert res.exit_code == 0, res.output

    def changed(rt_: Any, actuator: Any = None) -> Any:
        deps = make_deps(tmp_path, stand["clock"])
        deps.config_snapshot = {**deps.config_snapshot, "detector": {"window_minutes": 20}}
        return deps

    monkeypatch.setattr(cli, "incident_deps", changed)
    res = invoke("--configurations", "full", "--llms", "fake", "--runs", "2")
    assert res.exit_code == 2 and "another config digest" in res.output
    res = invoke("--configurations", "full", "--llms", "fake", "--runs", "2", "--allow-config-change")
    assert res.exit_code == 0, res.output
