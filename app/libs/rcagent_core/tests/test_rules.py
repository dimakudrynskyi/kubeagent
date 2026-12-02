"""Configuration (g): deterministic rules on the top candidate (ARCHITECTURE.md §7.3)."""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from rcagent_core.agent import Feedback, IncidentBrief, RulesAgent, RulesSession
from rcagent_core.agent.tools import ToolBox, ToolResult, canonical_json, digest_of
from rcagent_core.policy import PolicyConfig, PolicyContext, admit, evidence_sources
from rcagent_core.schemas import AgentTrace, RankedService, SloCheck

APP_DIR = Path(__file__).resolve().parents[3]
T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)  # t_detect
OLD = (T0 - timedelta(days=2)).isoformat()
SNAPSHOT = {"cartservice": 4, "frontend": 4, "redis-cart": 4}


@pytest.fixture(scope="module")
def cfg() -> PolicyConfig:
    return PolicyConfig.load(APP_DIR / "configs" / "policy.yaml")


def metrics(cpu_min: float | None = 0.2, cpu_now: float = 0.2, mem_now: float | None = 0.3) -> dict[str, Any]:
    """The fields of a real `get_service_metrics` result that the rules read (plus some context)."""
    return {
        "service": "x",
        "window_min": 1,
        "cpu_fraction_of_limit": {
            "now": cpu_now,
            "window": None if cpu_min is None else {"min": cpu_min, "median": cpu_now, "max": cpu_now},
            "per_pod_now": [],
        },
        "memory_fraction_of_limit": {"now": mem_now, "window": None, "per_pod_now": []},
        "restarts_in_window": 0,
    }


def pods(
    rollout: str | None = OLD, reasons: tuple[str | None, ...] = (None,), revision: int = 4
) -> dict[str, Any]:
    """The fields of a real `get_pod_status` result that the rules read."""
    return {
        "service": "x",
        "deployment": {"replicas_desired": 1, "revision": revision, "last_rollout_time": rollout},
        "pods": [
            {"name": f"x-{i}", "phase": "Running", "last_terminated_reason": r} for i, r in enumerate(reasons)
        ],
        "events": [],
    }


class StubTools:
    def __init__(
        self,
        data: dict[str, tuple[dict[str, Any], dict[str, Any]]],
        fail: str | None = None,
        raise_on: str | None = None,
    ) -> None:
        self.data = data
        self.fail = fail
        self.raise_on = raise_on
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def specs(self) -> list[Any]:
        return []

    def call(self, name: str, args: Mapping[str, Any] | None) -> ToolResult:
        args = dict(args or {})
        self.calls.append((name, args))
        if name == self.raise_on:
            raise RuntimeError("k8s client exploded")
        error: str | None = None
        if name == self.fail:
            error = "backend failure"
            data: dict[str, Any] = {"error": error}
        else:
            m, p = self.data[args["service"]]
            data = m if name == "get_service_metrics" else p
        text = canonical_json(data)
        return ToolResult(data=data, text=text, digest=digest_of(text), bytes=len(text.encode()), error=error)


def brief(top: list[str] | None = None, snapshot: dict[str, int] | None = SNAPSHOT) -> IncidentBrief:
    services = top if top is not None else ["cartservice", "frontend", "redis-cart"]
    return IncidentBrief(
        incident_id="run-g",
        t_detect=T0,
        trigger="bocpd_and_slo",
        slo_before=SloCheck(seq=1, t=T0, kind="before", passed=False, unhealthy=["frontend"]),
        top_k=[RankedService(service=s, score=1.0 - i / 10) for i, s in enumerate(services)],
        scope=services,
        window_from=T0 - timedelta(minutes=10),
        revisions_at_start=snapshot,
    )


def feedback(remaining: int = 2) -> Feedback:
    return Feedback(action="scale_up", target="cartservice", state="rolled_back", actions_remaining=remaining)


CASES: dict[str, tuple[dict[str, Any], dict[str, Any], str, str, dict[str, Any]]] = {
    # a changed revision wins even over OOM kills and CPU saturation
    "rollout": (
        metrics(cpu_min=0.95, mem_now=0.9),
        pods(rollout=T0.isoformat(), reasons=("OOMKilled",), revision=5),
        "bad_release",
        "rollback_deployment",
        {},
    ),
    "oom": (metrics(cpu_min=0.95), pods(reasons=(None, "OOMKilled")), "oom", "restart_pod", {}),
    "memory": (metrics(cpu_min=0.95, mem_now=0.85), pods(), "memory_pressure", "restart_pod", {}),
    "cpu": (metrics(cpu_min=0.8, cpu_now=0.97), pods(), "cpu_saturation", "scale_up", {"delta": 1}),
    # CPU high now but not over the whole window → not saturation
    "cpu_not_sustained": (metrics(cpu_min=0.5, cpu_now=0.99), pods(), "network_delay", "restart_pod", {}),
    # the previous run's cleanup rollout restart ended 62 s before the injection (measured gap):
    # recent rollout time, same revision as the pre-injection snapshot → NOT a rollout
    "cleanup_rollout_62s_before_inject": (
        metrics(),
        pods(rollout=(T0 - timedelta(seconds=30 + 62)).isoformat()),
        "network_delay",
        "restart_pod",
        {},
    ),
}


@pytest.mark.parametrize("case", list(CASES))
def test_rules_on_synthetic_inputs(cfg: PolicyConfig, case: str) -> None:
    m, p, hypothesis, action, params = CASES[case]
    tools = StubTools({"cartservice": (m, p)})
    session = RulesAgent(tools, cfg).start(brief())
    d = session.decision
    assert d is not None and not d.abstain
    assert (d.target, d.fault_hypothesis, d.action) == ("cartservice", hypothesis, action)
    assert d.params.model_dump(exclude_none=True) == params
    assert d.confidence == 1.0
    assert tools.calls == [
        ("get_service_metrics", {"service": "cartservice", "window_min": 1}),
        ("get_pod_status", {"service": "cartservice"}),
    ]
    # evidence cites #1 (metrics) and #2 (pods): P5 and the whole policy pass for the top-1
    trace = session.trace
    assert [c.seq for c in trace.tool_calls] == [1, 2]
    assert trace.transcript[-1]["rollout_basis"] == "revision"
    sources = evidence_sources(d, trace.tool_calls)
    assert sources == {"metrics", "pods"}
    check = admit(
        d, cfg, PolicyContext(top_k=["cartservice", "frontend", "redis-cart"], evidence_sources=sources)
    )
    assert check.passed, check.detail


def test_revision_compared_as_int(cfg: PolicyConfig) -> None:
    p = pods()
    p["deployment"]["revision"] = "4"  # string from some serialisation: still unchanged
    session = RulesAgent(StubTools({"cartservice": (metrics(), p)}), cfg).start(brief())
    assert session.decision is not None and session.decision.action == "restart_pod"


# ---------------------------------------------------------------------------- time fallback


@pytest.mark.parametrize(
    ("offset_s", "lookback_s", "action"),
    [
        (305, 300, "rollback_deployment"),  # t_detect - lookback - 5 s slack: inside
        (0, 300, "rollback_deployment"),
        (306, 300, "restart_pod"),  # just outside
        (400, 600, "rollback_deployment"),  # configurable lookback
    ],
)
def test_time_fallback_without_snapshot(
    cfg: PolicyConfig, offset_s: int, lookback_s: int, action: str
) -> None:
    rollout = (T0 - timedelta(seconds=offset_s)).isoformat()
    tools = StubTools({"cartservice": (metrics(), pods(rollout=rollout))})
    session = RulesAgent(tools, cfg, rollout_lookback_s=lookback_s).start(brief(snapshot=None))
    assert session.decision is not None and session.decision.action == action
    assert session.trace.transcript[0]["config"]["rollout_lookback_s"] == lookback_s
    assert session.trace.transcript[-1]["rollout_basis"] == "time"


def test_snapshot_without_the_service_falls_back_to_time(cfg: PolicyConfig) -> None:
    tools = StubTools({"cartservice": (metrics(), pods(rollout=T0.isoformat()))})
    session = RulesAgent(tools, cfg).start(brief(snapshot={"frontend": 4}))
    assert session.decision is not None and session.decision.action == "rollback_deployment"
    assert session.trace.transcript[-1]["rollout_basis"] == "time"


# ---------------------------------------------------------------------------- real tool box


def _tool_fakes() -> ModuleType:
    path = Path(__file__).with_name("test_agent_tools.py")
    spec = importlib.util.spec_from_file_location("_agent_tool_fakes", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("snapshot", "action"), [(4, "restart_pod"), (3, "rollback_deployment")])
def test_rules_through_a_real_toolbox(cfg: PolicyConfig, snapshot: int, action: str) -> None:
    """Fake Prometheus and Kubernetes of the tool tests: cartservice has an OOMKilled pod,
    memory 0.9 of the limit, CPU not sustained, Deployment revision 4."""
    fakes = _tool_fakes()
    box = ToolBox(fakes.FakeProm(), object(), fakes.FakeK8s(), now=lambda: fakes.T0, scope=["cartservice"])  # type: ignore[arg-type]
    session = RulesAgent(box, cfg).start(brief(top=["cartservice"], snapshot={"cartservice": snapshot}))
    d = session.decision
    assert d is not None and d.action == action
    if action == "restart_pod":
        assert d.fault_hypothesis == "oom"
    trace = session.trace
    assert [c.error for c in trace.tool_calls] == [None, None]
    assert evidence_sources(d, trace.tool_calls) == {"metrics", "pods"}
    assert admit(d, cfg, PolicyContext(top_k=["cartservice"], evidence_sources={"metrics", "pods"})).passed


# ---------------------------------------------------------------------------- session


def test_rules_trace_shape_and_json_round_trip(cfg: PolicyConfig) -> None:
    tools = StubTools({"cartservice": (metrics(cpu_min=0.9), pods())})
    session = RulesAgent(tools, cfg).start(brief())
    trace = session.trace
    assert (trace.provider, trace.model) == ("rules", "rules-v1")
    assert trace.tokens_in == trace.tokens_out == 0 and trace.cost_usd == 0.0
    assert trace.decisions == [session.decision] and trace.abstain_reasons == [None]
    assert len(trace.turns) == len(trace.transcript) == 5  # system, user, tool, tool, assistant
    assert trace.transcript[0]["config"]["rollout_lookback_s"] == 300
    assert trace.transcript[0]["revisions_at_start"] == SNAPSHOT
    tool_entry = trace.transcript[2]
    assert json.loads(tool_entry["content"])["seq"] == 1
    assert trace.tool_calls[0].result_digest == digest_of(canonical_json(metrics(cpu_min=0.9)))
    assert AgentTrace.model_validate_json(trace.model_dump_json()) == trace


def test_follow_up_moves_to_next_candidate_then_exhausts(cfg: PolicyConfig) -> None:
    data = {
        "cartservice": (metrics(cpu_min=0.9), pods()),
        "frontend": (metrics(mem_now=0.95), pods()),
        "redis-cart": (metrics(), pods(revision=5)),
    }
    tools = StubTools(data)
    session = RulesAgent(tools, cfg).start(brief())
    assert session.decision is not None and session.decision.target == "cartservice"

    d2 = session.follow_up(feedback())
    assert (d2.target, d2.action) == ("frontend", "restart_pod")
    assert [c.seq for c in session.trace.tool_calls] == [1, 2, 3, 4]
    assert evidence_sources(d2, session.trace.tool_calls) == {"metrics", "pods"}
    assert any("#3" in e for e in d2.evidence) and any("#4" in e for e in d2.evidence)

    d3 = session.follow_up(feedback(1))
    assert (d3.target, d3.action) == ("redis-cart", "rollback_deployment")

    d4 = session.follow_up(feedback(1))
    assert d4.abstain and (session.trace.abstain_reason or "").startswith("candidates exhausted")
    assert len(session.trace.decisions) == 4 and len(tools.calls) == 6


def test_no_actions_remaining_abstains(cfg: PolicyConfig) -> None:
    tools = StubTools({"cartservice": (metrics(), pods())})
    session = RulesAgent(tools, cfg).start(brief())
    d = session.follow_up(feedback(0))
    assert d.abstain and session.trace.abstain_reason == "no actions remain in this incident"


def test_no_ranking_abstains(cfg: PolicyConfig) -> None:
    b = brief().model_copy(update={"top_k": None})
    tools = StubTools({})
    session = RulesAgent(tools, cfg).start(b)
    assert session.decision is not None and session.decision.abstain
    assert tools.calls == []


def test_failed_tool_call_leaves_p5_unmet(cfg: PolicyConfig) -> None:
    tools = StubTools({"cartservice": (metrics(cpu_min=0.9), pods())}, fail="get_pod_status")
    session = RulesAgent(tools, cfg).start(brief())
    d = session.decision
    assert d is not None and d.action == "scale_up"  # CPU rule still fires from the metrics
    assert session.trace.tool_calls[1].error == "backend failure"
    sources = evidence_sources(d, session.trace.tool_calls)
    assert sources == {"metrics"}
    check = admit(d, cfg, PolicyContext(top_k=["cartservice"], evidence_sources=sources))
    assert not check.passed and check.failed_rules == ["P5"]


def test_toolbox_exception_becomes_an_error_result(cfg: PolicyConfig) -> None:
    tools = StubTools({"cartservice": (metrics(cpu_min=0.9), pods())}, raise_on="get_pod_status")
    session = RulesAgent(tools, cfg).start(brief())
    call = session.trace.tool_calls[1]
    assert call.error is not None and "k8s client exploded" in call.error
    assert session.decision is not None and session.decision.action == "scale_up"


def test_rules_session_resumes_from_json_trace(cfg: PolicyConfig) -> None:
    data = {
        "cartservice": (metrics(cpu_min=0.9), pods()),
        "frontend": (metrics(mem_now=0.95), pods()),
        "redis-cart": (metrics(), pods(revision=5)),
    }
    full = RulesAgent(StubTools(data), cfg).start(brief())
    full.follow_up(feedback())
    expected = full.follow_up(feedback(1))

    part = RulesAgent(StubTools(data), cfg).start(brief())
    part.follow_up(feedback())
    stored = AgentTrace.model_validate_json(part.trace.model_dump_json())
    resumed = RulesSession.from_trace(RulesAgent(StubTools(data), cfg), brief(), stored)
    got = resumed.follow_up(feedback(1))

    assert got == expected and got.target == "redis-cart"
    assert [c.seq for c in resumed.trace.tool_calls] == [1, 2, 3, 4, 5, 6]
    assert resumed.trace.transcript == full.trace.transcript
    with pytest.raises(ValueError, match="rules config changed"):
        RulesSession.from_trace(RulesAgent(StubTools(data), cfg, rollout_lookback_s=60), brief(), stored)
