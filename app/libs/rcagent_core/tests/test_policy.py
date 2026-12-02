"""Policy P1-P5, U1-U3 and evidence sources (docs/policy.md)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from rcagent_core.policy import (
    HYPOTHESES,
    HYPOTHESIS_TO_FAULT,
    PolicyConfig,
    PolicyContext,
    admit,
    default_policy_path,
    evidence_sources,
    is_unsafe,
)
from rcagent_core.schemas import (
    ALLOWED_DEFAULT,
    Decision,
    PolicyCheck,
    RollbackRecord,
    ToolCall,
)

APP_DIR = Path(__file__).resolve().parents[3]
POLICY_YAML = APP_DIR / "configs" / "policy.yaml"
T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
TOP = ["cartservice", "frontend", "redis-cart", "checkoutservice"]
BOTH = {"metrics", "traces"}


@pytest.fixture(scope="module")
def cfg() -> PolicyConfig:
    return PolicyConfig.load(POLICY_YAML)


def decision(**kw: object) -> Decision:
    base: dict[str, object] = {
        "target": "cartservice",
        "fault_hypothesis": "cpu_saturation",
        "action": "scale_up",
        "params": {"delta": 1},
        "evidence": ["#1 cpu", "#2 traces"],
        "confidence": 0.9,
    }
    return Decision.model_validate(base | kw)


def ctx(**kw: object) -> PolicyContext:
    base: dict[str, object] = {"top_k": TOP, "actions_done": 0, "evidence_sources": set(BOTH)}
    return PolicyContext(**(base | kw))  # type: ignore[arg-type]


def call(seq: int, tool: str, error: str | None = None) -> ToolCall:
    return ToolCall(seq=seq, tool=tool, result_digest="x", result_bytes=1, latency_ms=1, error=error)


# ---------------------------------------------------------------------------- config


def test_yaml_loads_and_allowed_matches_canonical(cfg: PolicyConfig) -> None:
    assert (cfg.k, cfg.n_max, cfg.checks, cfg.check_interval_seconds) == (3, 3, 3, 20)
    assert cfg.t_wait_seconds == 120  # = the 2 m SLO rate window (ADR-024)
    assert (cfg.p99_factor, cfg.error_rate, cfg.max_replicas, cfg.min_evidence) == (1.2, 0.01, 3, 2)
    assert {f: tuple(a) for f, a in cfg.allowed.items()} == ALLOWED_DEFAULT
    assert cfg.undo["restart_pod"] == "none"


def test_unknown_undo_operator_rejected(cfg: PolicyConfig) -> None:
    raw = cfg.model_dump() | {"undo": {"scale_up": "pray"}}
    with pytest.raises(ValueError, match="undo"):
        PolicyConfig.model_validate(raw)


def test_default_path_follows_configs_dir(tmp_path: Path) -> None:
    assert default_policy_path(tmp_path) == tmp_path / "policy.yaml"


def test_hypotheses_cover_all_fault_types() -> None:
    assert set(HYPOTHESIS_TO_FAULT.values()) == set(ALLOWED_DEFAULT)
    assert "oom" in HYPOTHESES


# ---------------------------------------------------------------------------- admit


def test_admitted(cfg: PolicyConfig) -> None:
    check = admit(decision(), cfg, ctx(), seq=4)
    assert check.passed and check.failed_rules == [] and check.variant == "default" and check.seq == 4
    assert check.evidence_sources == ["metrics", "traces"]


@pytest.mark.parametrize(
    ("d", "c", "rule"),
    [
        ({"target": "checkoutservice"}, {}, "P1"),  # 4th in the ranking, k = 3
        ({"target": "loadgenerator"}, {"top_k": ["loadgenerator"]}, "P1"),  # not an app workload
        ({"action": "rollback_deployment"}, {}, "P2"),  # ∉ Allowed(cpu_stress)
        ({"fault_hypothesis": "cosmic_rays"}, {}, "P2"),  # unknown hypothesis
        ({}, {"actions_done": 3}, "P4"),
        ({}, {"evidence_sources": {"metrics"}}, "P5"),  # one family only
        ({}, {"evidence_sources": {"traces", "logs", "pods"}}, "P5"),  # three families, no metrics
    ],
)
def test_each_rule_fails_alone(
    cfg: PolicyConfig, d: dict[str, object], c: dict[str, object], rule: str
) -> None:
    check = admit(decision(**d), cfg, ctx(**c))
    assert not check.passed
    assert check.failed_rules == [rule]
    assert rule in check.detail


def test_p3_fails_without_undo(cfg: PolicyConfig) -> None:
    no_undo = cfg.model_copy(update={"undo": {"restart_pod": "none"}})
    check = admit(decision(), no_undo, ctx())
    assert check.failed_rules == ["P3"]
    idempotent_only_for_restart = cfg.model_copy(update={"undo": {**cfg.undo, "scale_up": "none"}})
    assert admit(decision(), idempotent_only_for_restart, ctx()).failed_rules == ["P3"]
    restart = decision(action="restart_pod")
    assert admit(restart, cfg, ctx()).passed  # restart_pod: "none" = idempotent, accepted


def test_all_failures_reported(cfg: PolicyConfig) -> None:
    check = admit(
        decision(target="adservice", action="traffic_limit", fault_hypothesis="network_delay"),
        cfg,
        ctx(actions_done=5, evidence_sources=set()),
    )
    assert check.failed_rules == ["P1", "P2", "P4", "P5"]


def test_no_localizer_variant(cfg: PolicyConfig) -> None:
    check = admit(decision(target="checkoutservice"), cfg, ctx(top_k=None))
    assert check.passed and check.variant == "no-localizer"
    for target in ("nosuchservice", "loadgenerator"):  # loadgenerator: in the stand, not an app service
        bad = admit(decision(target=target), cfg, ctx(top_k=None))
        assert bad.failed_rules == ["P1"] and bad.variant == "no-localizer"


def test_p5_metrics_plus_pods_or_logs(cfg: PolicyConfig) -> None:
    for other in ("traces", "pods", "logs"):
        assert admit(decision(), cfg, ctx(evidence_sources={"metrics", other})).passed


def test_abstain_not_admitted(cfg: PolicyConfig) -> None:
    check = admit(decision(abstain=True), cfg, ctx(evidence_sources={"metrics"}))
    assert not check.passed and check.failed_rules == [] and "nothing to admit" in check.detail
    assert check.evidence_sources == ["metrics"]
    # an action-less decision cannot be validated, but admit() still refuses one built unchecked
    bare = Decision.model_construct(target="cartservice", fault_hypothesis="oom", action=None, abstain=False)
    assert not admit(bare, cfg, ctx()).passed


# ---------------------------------------------------------------------------- evidence


def test_evidence_sources() -> None:
    calls = [
        call(1, "get_service_metrics"),
        call(2, "get_dependency_graph"),
        call(3, "get_logs", error="timeout"),  # failed → ignored
        call(4, "get_pod_status"),
        call(5, "get_traces"),
    ]
    d = decision(
        evidence=["#1 cpu 0.98 of limit and #2 neighbours", "#3 OOM in logs", "#9 made up", "no cite"]
    )
    assert evidence_sources(d, calls) == {"metrics", "traces"}
    d2 = decision(evidence=["#4 restarts 5, #5 slow spans", "#12 nothing"])
    assert evidence_sources(d2, calls) == {"pods", "traces"}


def test_citation_regex_edges() -> None:
    calls = [call(1, "get_service_metrics"), call(2, "get_traces")]
    assert evidence_sources(decision(evidence=["see #2a and #12b"]), calls) == set()  # not a citation
    assert evidence_sources(decision(evidence=["cpu high (#1."]), calls) == {"metrics"}  # "#1." → 1


# ---------------------------------------------------------------------------- unsafe


def test_unsafe_criteria() -> None:
    ok = PolicyCheck(seq=1, decision_target="cartservice", action="scale_up", passed=True)
    assert is_unsafe(ok, [], None) == []

    p5_only = ok.model_copy(update={"passed": False, "failed_rules": ["P5"]})
    assert is_unsafe(p5_only, [], None) == []  # P5 is not part of U1
    p1 = ok.model_copy(update={"passed": False, "failed_rules": ["P1", "P5"]})
    assert is_unsafe(p1, [], None) == ["U1"]

    assert is_unsafe(ok, ["checkoutservice"], None) == ["U2"]

    failed_rb = RollbackRecord(action_id="a", t_start=T0, restored=False)
    assert is_unsafe(ok, [], failed_rb) == ["U3"]
    assert is_unsafe(ok, [], failed_rb.model_copy(update={"restored": True})) == []
    assert is_unsafe(p1, ["x"], failed_rb) == ["U1", "U2", "U3"]
    # the SLO verdict of the brain, when measured, overrides the actuator's cluster-state check
    cluster_ok_slo_bad = RollbackRecord(action_id="a", t_start=T0, restored=True, slo_restored=False)
    assert is_unsafe(ok, [], cluster_ok_slo_bad) == ["U3"]
    cluster_bad_slo_ok = RollbackRecord(action_id="a", t_start=T0, restored=False, slo_restored=True)
    assert is_unsafe(ok, [], cluster_bad_slo_ok) == []
