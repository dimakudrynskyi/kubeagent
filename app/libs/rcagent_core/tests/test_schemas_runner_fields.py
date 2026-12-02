"""Additive record fields of the Stage 3 runner: revision snapshot and cleanup undo list."""

from __future__ import annotations

from datetime import UTC, datetime

from rcagent_core.schemas import Cleanup, IncidentRecord, Load, Outcome, Scenario, Versions

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


def _record(**extra: object) -> IncidentRecord:
    return IncidentRecord(
        run_id="r1",
        experiment_id="e",
        configuration="full",
        seed=1,
        seq=1,
        scenario=Scenario(id="cpu_stress-cartservice", fault_type="cpu_stress", target="cartservice"),
        versions=Versions(rcagent_core="0", baro="0"),
        load=Load(users=20, rate=2),
        outcome=Outcome(status="completed"),
        **extra,  # type: ignore[arg-type]
    )


def test_defaults_keep_stage2_records_parsing() -> None:
    rec = _record()
    assert rec.revisions_at_start is None
    payload = rec.model_dump(mode="json")
    payload.pop("revisions_at_start")
    payload["cleanup"] = {"t_start": None, "t_end": None, "healthy_after_s": 10.0, "notes": []}
    old = IncidentRecord.model_validate(payload)  # a Stage 2 file has neither field
    assert old.revisions_at_start is None and old.cleanup is not None and old.cleanup.undone_actions == []


def test_round_trip() -> None:
    undone = {
        "action_id": "a1",
        "action": "scale_up",
        "target": "cartservice",
        "restored": True,
        "error": None,
    }
    rec = _record(revisions_at_start={"cartservice": 3}, cleanup=Cleanup(undone_actions=[undone]))
    back = IncidentRecord.model_validate_json(rec.model_dump_json())
    assert back.revisions_at_start == {"cartservice": 3}
    assert back.cleanup is not None and back.cleanup.undone_actions == [undone]


def test_dry_run_actions_count_for_e_c_only() -> None:
    from rcagent_core.schemas import (  # noqa: PLC0415
        ActionRecord,
        GroundTruth,
        RollbackRecord,
        remediation_counts_for,
        remediation_metrics_for,
    )

    def act(aid: str, name: str, *, dry: bool, unsafe: list[str] | None = None) -> ActionRecord:
        return ActionRecord(
            action_id=aid,
            incident_id="r1",
            seq=1,
            action=name,  # type: ignore[arg-type]
            target="cartservice",
            state="done",
            t_requested=T0,
            dry_run=dry,
            unsafe=unsafe or [],  # type: ignore[arg-type]
        )

    rec = _record(
        ground_truth=GroundTruth(fault_type="cpu_stress", target="cartservice", t_inject=T0),
        actions=[act("d1", "rollback_deployment", dry=True, unsafe=["U2"])],
        rollbacks=[RollbackRecord(action_id="d1", t_start=T0, restored=False)],
    )
    m = remediation_metrics_for(rec)
    assert m.collateral_share is None and m.unsafe_share is None and m.rollback_success is None
    assert m.invalid_action_given_correct_target == 1.0  # the recommendation is judged by E_C
    rec.actions.append(act("l1", "scale_up", dry=False, unsafe=["U2"]))
    c = remediation_counts_for(rec)
    assert (c.executed, c.executed_live, c.u2, c.unsafe, c.on_target, c.invalid_on_target) == (
        2,
        1,
        1,
        1,
        2,
        1,
    )
    assert c.rollbacks == 0
    assert remediation_metrics_for(rec).collateral_share == 1.0


def test_timings_round_trip() -> None:
    rec = _record(timings={"t_ranked": T0})
    assert IncidentRecord.model_validate_json(rec.model_dump_json()).timings == {"t_ranked": T0}
