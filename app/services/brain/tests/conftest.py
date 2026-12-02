"""Fixtures of the brain tests: a fake world (scripted SLO, fake LLM, fake actuator, fake Django,
fake clock) around a real `Orchestrator` and a real SQLite stage store. No cluster, no LLM, no
network."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from rcagent_brain.deps import BrainDeps
from rcagent_brain.models import BrainLimits, RemediateRequest
from rcagent_brain.orchestrator import Orchestrator
from rcagent_brain.stages import StageStore
from rcagent_brain.testing import (
    T0,
    FakeActuatorClient,
    FakeClock,
    FakeDjango,
    Sample,
    ScriptedHub,
    ScriptedSlo,
    StubTools,
)
from rcagent_core.llm.base import LLMReply, LLMsFile, load_llms
from rcagent_core.llm.budget import Budget
from rcagent_core.llm.fake_adapter import FakeAdapter, default_script
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import Baseline, Decision, Detection, RankedService, Ranking
from rcagent_core.telemetry.jaeger import Edge

CONFIGS = Path(__file__).resolve().parents[3] / "configs"
STAND_POLICY = PolicyConfig.load(CONFIGS / "policy.yaml")
# Most scenarios use the fixed M-check verification (window = one series, no p99 floor: the protocol
# before ADR-025), which keeps their sample lists short; the series tests use STAND_POLICY.
POLICY = STAND_POLICY.model_copy(update={"verify_window_seconds": None, "p99_floor_ms": 0.0})
LLMS = load_llms(CONFIGS / "llms.yaml")

BASELINE = Baseline(
    t_from=T0 - timedelta(minutes=10),
    t_to=T0 - timedelta(minutes=5),
    p99_ms={"frontend": 50.0, "cartservice": 20.0, "checkoutservice": 100.0, "currencyservice": 10.0},
    error_rate={},
    rps={"frontend": 5.6},
)
HEALTHY: Sample = {
    "frontend": (40.0, 0.0),
    "cartservice": (15.0, 0.0),
    "checkoutservice": (90.0, 0.0),
    "currencyservice": (8.0, 0.0),
}
FAULTY: Sample = {**HEALTHY, "frontend": (200.0, 0.0), "cartservice": (400.0, 0.0)}
# frontend still slow and a healthy service (currencyservice) regressed: collateral
COLLATERAL: Sample = {**FAULTY, "currencyservice": (90.0, 0.0)}

DETECTION = Detection(t_detect=T0 - timedelta(seconds=30), trigger="bocpd_and_slo")
RANKING = Ranking(
    version="fse-baro==0.2.2",
    window_from=T0 - timedelta(minutes=10),
    window_to=T0,
    anomaly_index=40,
    ranks=[
        RankedService(service="cartservice", score=0.9),
        RankedService(service="frontend", score=0.5),
        RankedService(service="checkoutservice", score=0.3),
        RankedService(service="adservice", score=0.1),
    ],
)
EDGES = [Edge("frontend", "cartservice", 100), Edge("checkoutservice", "cartservice", 10)]


def abstain_reply() -> LLMReply:
    return LLMReply(
        text="",
        structured=Decision(abstain=True).model_dump(mode="json"),
        tokens_in=100,
        tokens_out=20,
        latency_ms=0,
        stop_reason="end_turn",
    )


def request(
    configuration: str = "full",
    *,
    mode: str = "auto",
    run_id: str = "run-1",
    llm: str | None = "fake",
    ranking: Ranking | None = RANKING,
    limits: BrainLimits | None = None,
    **extra: Any,
) -> RemediateRequest:
    return RemediateRequest.model_validate(
        {
            "run_id": run_id,
            "configuration": configuration,
            "llm": llm,
            "mode": mode,
            "baseline": BASELINE,
            "detection": DETECTION,
            "ranking": ranking,
            "policy": POLICY,
            "llms": LLMS,
            "limits": limits or BrainLimits(),
            **extra,
        }
    )


@dataclass
class World:
    """One fake world; `orchestrator()` builds a new Orchestrator on the same DB (a "restart")."""

    db: Path
    clock: FakeClock
    slo: ScriptedSlo
    actuator: FakeActuatorClient
    django: FakeDjango
    hub: ScriptedHub
    script: list[LLMReply]
    budget: Budget | None = None
    adapters: list[FakeAdapter] = field(default_factory=list)
    toolboxes: list[StubTools] = field(default_factory=list)
    tool_data: dict[str, Any] = field(default_factory=dict)

    def adapter_factory(self, name: str, llms: LLMsFile) -> FakeAdapter:
        adapter = FakeAdapter(llms.providers[name], self.script)
        self.adapters.append(adapter)
        return adapter

    def toolbox_factory(self, scope: list[str]) -> StubTools:
        tools = StubTools(scope, **self.tool_data)
        self.toolboxes.append(tools)
        return tools

    def deps(self) -> BrainDeps:
        return BrainDeps(
            store=StageStore(f"sqlite:///{self.db}", clock=self.clock),
            slo_source=self.slo,
            toolbox_factory=self.toolbox_factory,
            edges=lambda _t: list(EDGES),
            actuator=self.actuator,
            adapter_factory=self.adapter_factory,
            django=self.django,
            budget=self.budget,
            llms=LLMS,
            hub=self.hub,
            clock=self.clock,
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
            approval_poll_seconds=5.0,
        )

    def orchestrator(self) -> Orchestrator:
        return Orchestrator(self.deps())


MakeWorld = Callable[..., World]


@pytest.fixture
def make_world(tmp_path: Path) -> MakeWorld:
    def make(
        samples: list[Sample],
        script: list[LLMReply] | None = None,
        *,
        outcomes: dict[int, str] | None = None,
        **actuator_kwargs: Any,
    ) -> World:
        clock = FakeClock()
        return World(
            db=tmp_path / "brain.db",
            clock=clock,
            slo=ScriptedSlo(samples),
            actuator=FakeActuatorClient(clock, outcomes, **actuator_kwargs),
            django=FakeDjango(),
            hub=ScriptedHub(clock),
            script=list(script if script is not None else default_script("cartservice")),
        )

    return make


class Kit:
    """Test data and helpers, exposed as the `kit` fixture (tests cannot import conftest)."""

    BASELINE = BASELINE
    HEALTHY = HEALTHY
    FAULTY = FAULTY
    COLLATERAL = COLLATERAL
    RANKING = RANKING
    POLICY = POLICY
    STAND_POLICY = STAND_POLICY
    LLMS = LLMS
    T0 = T0
    request = staticmethod(request)
    abstain_reply = staticmethod(abstain_reply)
    default_script = staticmethod(default_script)


@pytest.fixture
def kit() -> type[Kit]:
    return Kit
