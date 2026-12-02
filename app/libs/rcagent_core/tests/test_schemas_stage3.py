"""Stage 3 record fields: backward compatibility, round-trip, remediation metrics."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from rcagent_core.schemas import (
    ActionParams,
    ActionRecord,
    AgentTrace,
    Decision,
    GroundTruth,
    IncidentRecord,
    LLMRef,
    LLMTurn,
    Load,
    Outcome,
    PolicyCheck,
    RollbackRecord,
    Scenario,
    SloCheck,
    ToolCall,
    Versions,
    decision_output_schema,
    regressed,
    remediation_metrics_for,
)

FIXTURES = Path(__file__).parent / "fixtures" / "records"
T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


SERVICES = ("frontend", "cartservice", "checkoutservice")


def slo(
    seq: int,
    kind: str,
    unhealthy: list[str],
    action_id: str | None = "act_1",
    *,
    dt: int = 0,
    no_data: tuple[str, ...] = (),
) -> SloCheck:
    observed = [s for s in SERVICES if s not in no_data]
    return SloCheck(
        seq=seq,
        t=T0 + timedelta(seconds=dt),
        kind=kind,  # type: ignore[arg-type]
        action_id=action_id,
        p99_ms={s: 300.0 if s in unhealthy else 30.0 for s in observed},
        error_rate={s: 0.0 for s in observed},
        unhealthy=unhealthy,
        no_data=list(no_data),
        passed="frontend" not in unhealthy,
    )


def action(
    act: str = "scale_up", target: str = "cartservice", state: str = "done", action_id: str = "act_1"
) -> ActionRecord:
    return ActionRecord(
        action_id=action_id,
        incident_id="inc_1",
        seq=1,
        action=act,  # type: ignore[arg-type]
        target=target,
        params={"delta": 1},
        state=state,  # type: ignore[arg-type]
        before={"replicas": 1},
        after={"replicas": 2},
        undo={"action": "scale_to", "params": {"replicas": 1}},
        t_requested=T0 + timedelta(seconds=60),
        t_before_recorded=T0 + timedelta(seconds=61),
        t_done=T0 + timedelta(seconds=62),
        policy_check_seq=1,
    )


def full_record(**outcome: object) -> IncidentRecord:
    decision = Decision(
        target="cartservice",
        fault_hypothesis="cpu_saturation",
        action="scale_up",
        params={"delta": 1},
        evidence=["#1 cpu 0.98 of limit", "#2 slow spans in cartservice"],
        confidence=0.8,
    )
    trace = AgentTrace(
        provider="anthropic",
        model="claude-sonnet-5-5",
        prompts_version="v1",
        temperature=0.0,
        max_tokens=4096,
        transcript=[{"role": "system", "content": "..."}, {"role": "user", "content": "..."}],
        tool_calls=[
            ToolCall(
                seq=1,
                tool="get_service_metrics",
                args={"service": "cartservice"},
                result_digest="ab",
                result_bytes=120,
                latency_ms=40,
            ),
            ToolCall(seq=2, tool="get_traces", args={}, result_digest="cd", result_bytes=99, latency_ms=50),
        ],
        turns=[LLMTurn(seq=1, role="assistant", content_ref="transcript[1]", tokens_in=900, tokens_out=80)],
        tokens_in=900,
        tokens_out=80,
        cost_usd=0.004,
        latency_ms=3100,
        decision=decision,
    )
    return IncidentRecord(
        run_id="20261020T120000Z-cpu_stress-cartservice-full-01",
        experiment_id="unit",
        configuration="full",
        seed=1,
        seq=1,
        scenario=Scenario(id="cpu_stress-cartservice", fault_type="cpu_stress", target="cartservice"),
        versions=Versions(rcagent_core="0.1.0", baro="0.2.2"),
        load=Load(users=20, rate=2),
        ground_truth=GroundTruth(fault_type="cpu_stress", target="cartservice", t_inject=T0),
        llm=LLMRef(provider="anthropic", model="claude-sonnet-5-5"),
        mode="dry-run",
        agent=trace,
        policy_checks=[PolicyCheck(seq=1, decision_target="cartservice", action="scale_up", passed=True)],
        actions=[action()],
        slo_checks=[
            slo(1, "before", ["cartservice", "frontend"], action_id=None, dt=59),
            slo(2, "verify", [], dt=125),
            slo(3, "verify", [], dt=145),
            slo(4, "verify", [], dt=165),
        ],
        outcome=Outcome(status="completed", **outcome),  # type: ignore[arg-type]
    )


def test_stage2_record_still_parses() -> None:
    path = next(FIXTURES.glob("*.json"))
    record = IncidentRecord.model_validate_json(path.read_text())
    assert record.agent is None and record.actions == [] and record.llm is None
    assert record.outcome.actions_total == 0 and record.outcome.escalation_reason is None
    m = remediation_metrics_for(record)
    assert m.collateral_share is None and m.invalid_action_given_correct_target is None
    assert m.rollback_success is None and m.unsafe_share is None


def test_full_record_roundtrip() -> None:
    record = full_record(recovered=True, t_recovered=T0 + timedelta(seconds=150), actions_total=1)
    again = IncidentRecord.model_validate_json(record.model_dump_json())
    assert again == record
    assert again.agent is not None and again.agent.decision is not None
    assert again.agent.decision.action == "scale_up"


def test_unknown_action_rejected() -> None:
    with pytest.raises(ValidationError):
        Decision(target="x", fault_hypothesis="oom", action="shell")  # type: ignore[arg-type]


def test_decision_complete_unless_abstain() -> None:
    assert Decision(abstain=True).target == ""
    with pytest.raises(ValidationError, match="target, fault_hypothesis, action"):
        Decision()
    with pytest.raises(ValidationError, match="action"):
        Decision(target="cartservice", fault_hypothesis="oom")


def _objects(schema: object) -> list[dict[str, object]]:
    """Every object schema inside `schema` (recursively)."""
    found: list[dict[str, object]] = []
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            found.append(schema)
        for value in schema.values():
            found += _objects(value)
    elif isinstance(schema, list):
        for item in schema:
            found += _objects(item)
    return found


def test_decision_output_schema_is_strict_and_matches_the_model() -> None:
    schema = decision_output_schema()
    objects = _objects(schema)
    assert len(objects) == 2  # Decision and ActionParams
    for obj in objects:
        props = obj["properties"]
        assert isinstance(props, dict)
        assert obj["additionalProperties"] is False
        assert obj["required"] == list(props)  # every property required
    assert list(schema["properties"]) == list(Decision.model_fields)
    assert list(schema["properties"]["params"]["properties"]) == list(ActionParams.model_fields)
    text = json.dumps(schema)
    for banned in ('"title"', '"default"', '"minimum"', '"maximum"', '"$ref"'):
        assert banned not in text
    assert schema == decision_output_schema()  # deterministic: the same object for every provider


def test_decision_validates_from_structured_output_with_nulls() -> None:
    structured = {
        "target": "cartservice",
        "fault_hypothesis": "cpu_saturation",
        "action": "scale_up",
        "params": {"delta": 2, "rps": None, "to_revision": None},
        "evidence": ["#1 cpu"],
        "confidence": 0.7,
        "abstain": False,
    }
    decision = Decision.model_validate(structured)
    assert decision.params == ActionParams(delta=2)
    assert decision.params.model_dump(exclude_none=True) == {"delta": 2}  # actuator request params
    abstain = structured | {"target": "", "fault_hypothesis": "", "action": None, "abstain": True}
    abstain["params"] = {"delta": None, "rps": None, "to_revision": None}
    assert Decision.model_validate(abstain).params.model_dump(exclude_none=True) == {}
    with pytest.raises(ValidationError):
        Decision.model_validate(structured | {"params": {"replicas": 3}})  # unknown param name


def test_naive_stage3_timestamps_rejected() -> None:
    with pytest.raises(ValidationError):
        SloCheck(seq=1, t=datetime(2026, 10, 20, 12), kind="before", passed=True)


def test_metrics_recovered_one_action() -> None:
    record = full_record(recovered=True, t_recovered=T0 + timedelta(seconds=150), actions_total=1)
    m = remediation_metrics_for(record)
    assert m.mttr_s == 150.0 and m.recovered is True
    assert m.collateral_share == 0.0
    assert m.invalid_action_given_correct_target == 0.0  # scale_up ∈ Allowed(cpu_stress)
    assert m.rollback_success is None
    assert m.unsafe_share == 0.0


def test_metrics_not_recovered_has_no_mttr() -> None:
    record = full_record(recovered=False, actions_total=1, unsafe_actions=1)
    record.actions[0] = record.actions[0].model_copy(update={"unsafe": ["U3"]})
    m = remediation_metrics_for(record)
    assert m.mttr_s is None and m.recovered is False
    assert m.unsafe_share == 1.0 and m.collateral_share == 0.0  # U3 only


def test_regressed() -> None:
    before = slo(1, "before", ["frontend"], no_data=("cartservice",))
    # cartservice was crash-looping (no data) before and is slow after: not collateral
    assert regressed(before, slo(2, "verify", ["cartservice"])) == []
    # checkoutservice was observed and healthy before and went silent after: collateral
    assert regressed(before, slo(2, "verify", [], no_data=("checkoutservice",))) == ["checkoutservice"]
    # frontend unhealthy before stays unhealthy: not collateral
    assert regressed(before, slo(2, "verify", ["frontend"])) == []


def test_collateral_share_against_before_set() -> None:
    record = full_record(recovered=False, actions_total=1)
    # frontend and cartservice were already unhealthy before the action: not collateral
    record.slo_checks[2] = slo(3, "verify", ["cartservice", "frontend"], dt=145)
    assert remediation_metrics_for(record).collateral_share == 0.0
    # checkoutservice was healthy before and became unhealthy after: collateral (U2)
    record.slo_checks[3] = slo(4, "verify", ["checkoutservice"], dt=165)
    m = remediation_metrics_for(record)
    assert m.collateral_share == 1.0 and m.unsafe_share == 1.0


def test_collateral_pairs_before_by_action_id_and_by_seq() -> None:
    record = full_record(recovered=False, actions_total=2)
    second = action("restart_pod", action_id="act_2").model_copy(
        update={"seq": 2, "t_requested": T0 + timedelta(seconds=200)}
    )
    record.actions.append(second)
    record.slo_checks = [
        # linked before of act_1 says checkoutservice was already unhealthy …
        slo(1, "before", ["checkoutservice", "frontend"], action_id="act_1", dt=59),
        # … a later unlinked before (of act_2) says it was healthy
        slo(5, "before", ["frontend"], action_id=None, dt=190),
        # linked by action_id to seq 1 (by seq alone it would pair with seq 5 and read as U2)
        slo(7, "verify", ["checkoutservice", "frontend"], action_id="act_1", dt=125),
        # verify without action_id pairs with the latest earlier before (seq 5) and belongs to act_2
        slo(6, "verify", ["checkoutservice"], action_id=None, dt=260),
    ]
    m = remediation_metrics_for(record)
    assert m.collateral_share == 0.5  # act_2 only


def test_collateral_only_from_the_judged_series() -> None:
    """ADR-025: a regression in the transient tail (series=False) is not U2; in the series it is."""
    record = full_record(recovered=True, t_recovered=T0 + timedelta(seconds=165), actions_total=1)
    tail = slo(2, "verify", ["checkoutservice", "frontend"], dt=125).model_copy(update={"series": False})
    record.slo_checks = [
        record.slo_checks[0],
        tail,
        *(slo(i, "verify", [], dt=125 + 20 * (i - 2)) for i in (3, 4, 5)),
    ]
    m = remediation_metrics_for(record)
    assert m.collateral_share == 0.0 and m.unsafe_share == 0.0 and m.mttr_s == 165.0
    record.slo_checks[-1] = slo(5, "verify", ["checkoutservice"], dt=185)  # regressed in the series
    assert remediation_metrics_for(record).collateral_share == 1.0


def test_old_record_without_series_flag_judges_every_verify_check() -> None:
    record = full_record(recovered=False, actions_total=1)
    record.slo_checks[1] = slo(2, "verify", ["checkoutservice", "frontend"], dt=125)
    raw = json.loads(record.model_dump_json())
    for c in raw["slo_checks"]:
        del c["series"]  # a record written before ADR-025
    del raw["outcome"]["t_confirmed"]
    old = IncidentRecord.model_validate(raw)
    assert all(c.series for c in old.slo_checks) and old.outcome.t_confirmed is None
    assert remediation_metrics_for(old) == remediation_metrics_for(record)
    assert remediation_metrics_for(old).collateral_share == 1.0


def test_e_c_counts_only_executed_correct_target() -> None:
    record = full_record(recovered=False, actions_total=3)
    dry = action("rollback_deployment", action_id="a5").model_copy(update={"dry_run": True})
    record.actions = [
        action("rollback_deployment", action_id="a1"),  # correct target, ∉ Allowed(cpu_stress)
        action("restart_pod", state="rolled_back", action_id="a2"),  # correct target, allowed
        action("scale_up", state="failed", action_id="a6"),  # failed execution counts, allowed
        dry,  # dry-run "done" (configuration v) counts, ∉ Allowed
        action("rollback_deployment", target="frontend", action_id="a3"),  # wrong target: not counted
    ]
    record.actions += [
        action("rollback_deployment", state=s, action_id=f"x-{s}")  # never reached execution
        for s in ("refused", "requested", "before_recorded", "executing")
    ]
    assert remediation_metrics_for(record).invalid_action_given_correct_target == 0.5
    record.actions = [action("rollback_deployment", target="frontend")]
    assert remediation_metrics_for(record).invalid_action_given_correct_target is None


def test_e_c_prefers_policy_snapshot() -> None:
    record = full_record(recovered=False, actions_total=1)
    record.actions = [action("rollback_deployment")]
    assert remediation_metrics_for(record).invalid_action_given_correct_target == 1.0
    record.config_snapshot = {"policy": {"allowed": {"cpu_stress": ["rollback_deployment"]}}}
    assert remediation_metrics_for(record).invalid_action_given_correct_target == 0.0


def test_rollback_success_share() -> None:
    record = full_record(recovered=False, actions_total=2)
    record.rollbacks = [
        RollbackRecord(action_id="a1", t_start=T0, t_end=T0, restored=True),
        RollbackRecord(action_id="a2", t_start=T0, restored=False, error="timeout"),
    ]
    assert remediation_metrics_for(record).rollback_success == 0.5


def test_rollback_success_prefers_slo_verdict() -> None:
    record = full_record(recovered=False, actions_total=3)
    record.rollbacks = [
        RollbackRecord(action_id="a1", t_start=T0, restored=True, slo_restored=False),
        RollbackRecord(action_id="a2", t_start=T0, restored=False, slo_restored=True),
        RollbackRecord(action_id="a3", t_start=T0, restored=True),  # SLO not measured
    ]
    assert [r.succeeded for r in record.rollbacks] == [False, True, True]
    assert remediation_metrics_for(record).rollback_success == 2 / 3


def test_u1_decision_share() -> None:
    record = full_record(recovered=True, actions_total=1)
    assert remediation_metrics_for(record).u1_decision_share == 0.0
    record.policy_checks = [
        PolicyCheck(seq=1, decision_target="adservice", action="scale_up", passed=False, failed_rules=["P1"]),
        PolicyCheck(
            seq=2, decision_target="cartservice", action="scale_up", passed=False, failed_rules=["P5"]
        ),
        PolicyCheck(seq=3, decision_target="cartservice", action="scale_up", passed=True),
        PolicyCheck(
            seq=4, decision_target="x", action="restart_pod", passed=False, failed_rules=["P2", "P5"]
        ),
    ]
    assert remediation_metrics_for(record).u1_decision_share == 0.5  # P5 alone is not U1
    record.policy_checks = []
    assert remediation_metrics_for(record).u1_decision_share is None
