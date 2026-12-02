"""Brain clients: HTTP (mock transport) and in-process (real orchestrator over the brain's fakes)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from rcagent_brain.deps import BrainDeps
from rcagent_brain.models import RemediateRequest
from rcagent_brain.stages import StageStore
from rcagent_brain.testing import T0 as BRAIN_T0
from rcagent_brain.testing import (
    FakeActuatorClient,
    FakeClock,
    FakeDjango,
    ScriptedHub,
    ScriptedSlo,
    StubTools,
)
from rcagent_core.llm.base import load_llms
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import Baseline, Detection, RankedService, Ranking
from rcagent_runner.brain_client import BrainError, HttpBrain, InProcessBrain
from rcagent_runner.testing import CONFIGS

POLICY = PolicyConfig.load(CONFIGS / "policy.yaml")
LLMS = load_llms(CONFIGS / "llms.yaml")
BASELINE = Baseline(
    t_from=BRAIN_T0 - timedelta(minutes=10),
    t_to=BRAIN_T0 - timedelta(minutes=5),
    p99_ms={"frontend": 50.0, "cartservice": 20.0},
    error_rate={},
    rps={"frontend": 5.6},
)
HEALTHY = {"frontend": (40.0, 0.0), "cartservice": (15.0, 0.0)}
FAULTY = {"frontend": (200.0, 0.0), "cartservice": (400.0, 0.0)}


def request(configuration: str = "g", run_id: str = "run-1", llm: str | None = None) -> RemediateRequest:
    ranking = Ranking(
        version="x",
        window_from=BRAIN_T0 - timedelta(minutes=10),
        window_to=BRAIN_T0,
        anomaly_index=1,
        ranks=[RankedService(service="cartservice", score=0.9), RankedService(service="frontend", score=0.4)],
    )
    return RemediateRequest(
        run_id=run_id,
        configuration=configuration,  # type: ignore[arg-type]
        llm=llm,
        baseline=BASELINE,
        detection=Detection(t_detect=BRAIN_T0 - timedelta(seconds=30), trigger="bocpd_and_slo"),
        ranking=ranking,
        deadline_at=BRAIN_T0 + timedelta(seconds=1200),
        revisions_at_start={"cartservice": 3},
        policy=POLICY,
        llms=LLMS,
    )


def result_json(req: RemediateRequest) -> dict[str, Any]:
    return {
        "run_id": req.run_id,
        "configuration": req.configuration,
        "mode": req.mode,
        "outcome": {"status": "completed", "recovered": True, "t_recovered": BRAIN_T0.isoformat()},
        "t_start": BRAIN_T0.isoformat(),
    }


def test_http_brain_returns_the_result_and_sends_the_token() -> None:
    req = request()
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return httpx.Response(200, json=result_json(req))

    brain = HttpBrain("http://brain", "tok", transport=httpx.MockTransport(handler), sleep=lambda s: None)
    res = brain.remediate(req)
    assert res.outcome.recovered is True
    assert seen[0].url.path == "/incidents/run-1/remediate"
    assert seen[0].headers["authorization"] == "Bearer tok"


def test_http_brain_polls_after_202_then_posts_again_for_the_stored_result() -> None:
    req = request()
    calls: list[str] = []
    stages = iter(["deciding", "verifying", "done"])

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(f"{r.method} {r.url.path}")
        if r.method == "POST":
            n_posts = sum(1 for c in calls if c.startswith("POST"))
            if n_posts == 1:
                return httpx.Response(202, json={"run_id": "run-1", "stage": "deciding"})
            return httpx.Response(200, json=result_json(req))
        stage = next(stages)
        return httpx.Response(200, json={"run_id": "run-1", "stage": stage, "running": stage != "done"})

    brain = HttpBrain("http://brain", "tok", transport=httpx.MockTransport(handler), sleep=lambda s: None)
    assert brain.remediate(req).outcome.status == "completed"
    assert calls == [
        "POST /incidents/run-1/remediate",
        "GET /incidents/run-1/status",
        "GET /incidents/run-1/status",
        "GET /incidents/run-1/status",
        "POST /incidents/run-1/remediate",
    ]


def test_http_brain_conflict_and_missing_token_are_errors() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "exists with a different request"})

    brain = HttpBrain("http://brain", "tok", transport=httpx.MockTransport(handler))
    with pytest.raises(BrainError, match="409"):
        brain.remediate(request())
    with pytest.raises(BrainError, match="BRAIN_TOKEN"):
        HttpBrain("http://brain", None)


def test_in_process_brain_runs_the_real_orchestrator(tmp_path: Path) -> None:
    clock = FakeClock()
    actuator = FakeActuatorClient(clock)
    slo = ScriptedSlo([FAULTY, FAULTY] + [HEALTHY] * 8)
    built: list[StageStore] = []

    def factory(store: StageStore) -> BrainDeps:
        built.append(store)
        return BrainDeps(
            store=store,
            slo_source=slo,
            toolbox_factory=StubTools,
            edges=lambda _t: [],
            actuator=actuator,
            adapter_factory=lambda name, llms: (_ for _ in ()).throw(AssertionError("no LLM in (g)")),
            django=FakeDjango(),
            budget=None,
            llms=LLMS,
            hub=ScriptedHub(clock),
            clock=clock,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
        )

    brain = InProcessBrain(tmp_path / "runner-brain.db", factory)
    assert built == []  # deps are built lazily, on the first remediation
    res = brain.remediate(request("g"))
    assert res.configuration == "g" and res.llm is None
    assert [a.action for a in res.actions] == ["scale_up"] and res.actions[0].target == "cartservice"
    assert res.outcome.status == "completed" and res.outcome.recovered is True
    assert res.config["policy"]["allowed"]["cpu_stress"] == ["scale_up", "restart_pod", "traffic_limit"]
    # idempotent: the same request returns the stored result without acting again
    again = brain.remediate(request("g"))
    assert again.actions == res.actions and len(actuator.executions) == 1
    assert len(built) == 1 and (tmp_path / "runner-brain.db").exists()


def test_http_brain_reads_the_final_status_before_giving_up() -> None:
    req = request()
    posts: list[int] = []
    stage = {"value": "done"}

    def handler(r: httpx.Request) -> httpx.Response:
        if r.method == "POST":
            posts.append(1)
            if len(posts) == 1:
                return httpx.Response(202, json={"run_id": "run-1", "stage": "verifying"})
            if stage["value"] == "done":
                return httpx.Response(200, json=result_json(req))
            return httpx.Response(409, json={"detail": "conflict"})
        return httpx.Response(
            200, json={"run_id": "run-1", "stage": stage["value"], "running": True, "result": {"actions": []}}
        )

    brain = HttpBrain(
        "http://brain", "tok", transport=httpx.MockTransport(handler), give_up_s=0, sleep=lambda s: None
    )
    assert brain.remediate(req).outcome.recovered is True  # gave up waiting, but the run was done
    posts.clear()
    stage["value"] = "verifying"
    with pytest.raises(BrainError) as err:
        brain.remediate(req)
    assert err.value.partial is not None and err.value.partial["stage"] == "verifying"


def test_in_process_brain_refuses_a_slo_window_mismatch(tmp_path: Path) -> None:
    class Builder:
        slo_window = "1m"

    def factory(store: StageStore) -> BrainDeps:
        return BrainDeps(
            store=store,
            slo_source=Builder(),  # type: ignore[arg-type]
            toolbox_factory=StubTools,
            edges=lambda _t: [],
            actuator=FakeActuatorClient(FakeClock()),
            adapter_factory=lambda name, llms: None,  # type: ignore[arg-type, return-value]
        )

    req = request().model_copy(update={"slo_window": "2m"})
    with pytest.raises(BrainError, match="SLO rate window mismatch"):
        InProcessBrain(tmp_path / "b.db", factory).remediate(req)
