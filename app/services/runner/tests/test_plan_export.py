"""Matrix plan, run validation, resume keys and the Stage 3 export on synthetic records."""

from __future__ import annotations

import csv
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from rcagent_core.schemas import (
    IncidentRecord,
    PolicyCheck,
    RollbackRecord,
    SloCheck,
)
from rcagent_runner.export import (
    agent_final_target,
    localization_for,
    recovered_by_correct_action,
    recovered_by_valid_action,
    recovery_action_name,
    slices,
    traffic_limit_shed_rates,
    write_export,
)
from rcagent_runner.runspec import expand_plan, record_key, record_llm, validate_run, variants
from rcagent_runner.scenarios import load_scenarios
from rcagent_runner.testing import CONFIGS, T0, action, record

SCENARIOS = load_scenarios(CONFIGS / "scenarios.yaml")
ALL_CONFS = ["a", "b", "v", "g", "full"]


def test_plan_size_and_llm_free_configurations() -> None:
    plan = expand_plan(SCENARIOS, ALL_CONFS, ["claude", "gemini"], runs=3, seed=42)
    assert len(plan) == 12 * 3 * (2 + 3 * 2) == 288
    per_conf = Counter((p.configuration, p.llm) for p in plan)
    assert per_conf[("a", None)] == per_conf[("g", None)] == 36
    assert per_conf[("full", "claude")] == per_conf[("b", "gemini")] == per_conf[("v", "claude")] == 36
    assert not any(p.llm for p in plan if p.configuration in ("a", "g"))
    assert len({p.key for p in plan}) == 288
    # seeded and reproducible; another seed gives another order
    assert plan == expand_plan(SCENARIOS, ALL_CONFS, ["claude", "gemini"], runs=3, seed=42)
    assert plan != expand_plan(SCENARIOS, ALL_CONFS, ["claude", "gemini"], runs=3, seed=7)
    # configurations alternate: each (scenario, seq) block holds all 8 variants back to back
    for i in range(0, 288, 8):
        block = plan[i : i + 8]
        assert len({(p.scenario.id, p.seq) for p in block}) == 1
        assert len({(p.configuration, p.llm) for p in block}) == 8
    assert {p.configuration for p in plan[:8]} == set(ALL_CONFS)
    # three LLMs: 12 x 3 x (2 + 9)
    assert len(expand_plan(SCENARIOS, ALL_CONFS, ["claude", "gemini", "ollama"], runs=3, seed=1)) == 396


def test_variants_and_validation() -> None:
    assert variants(["a", "full"], ["claude", "gemini"]) == [
        ("a", None),
        ("full", "claude"),
        ("full", "gemini"),
    ]
    known = ["claude", "gemini", "fake"]
    assert validate_run("a", None, "auto", known) == {}
    assert "llm" in validate_run("a", "claude", "auto", known)
    assert "mode" in validate_run("g", None, "dry-run", known)
    assert "mode" in validate_run("v", "claude", "auto", known)
    assert validate_run("v", "claude", "dry-run", known) == {}
    assert "llm" in validate_run("b", None, "auto", known)
    assert "llm" in validate_run("full", "gpt", "auto", known)
    assert validate_run("full", "claude", "human-approve", known) == {}
    assert "configuration" in validate_run("z", None, "auto", known)


# ---------------------------------------------------------------------------- synthetic records


def test_b_localization_uses_the_agents_final_target() -> None:
    hit = record("b", llm="claude", agent_target="cartservice")
    miss = record("b", llm="claude", agent_target="frontend")
    none = record("b", llm="claude")
    assert agent_final_target(hit) == "cartservice"  # the abstention after it does not erase it
    assert localization_for(hit)[0].ac1 == 1 and localization_for(hit)[1] == "agent_target"
    assert localization_for(miss)[0].reciprocal_rank == 0.0
    assert localization_for(none)[0].ac3 == 0
    full = record("full", llm="claude", rank=["frontend", "cartservice"], agent_target="frontend")
    assert localization_for(full)[0].rank_of_truth == 2  # other configurations: the localizer ranking


def test_resume_key_of_stage2_and_stage3_records() -> None:
    assert record_key(record("a", stage2=True, rank=["cartservice"])) == (
        "cpu_stress-cartservice",
        "a",
        None,
        1,
    )
    assert record_llm(record("full", llm="gemini")) == "gemini"
    brain_only = record("full", stage2=True)
    brain_only.config_snapshot["llm"] = {"name": "claude", "provider": "anthropic"}
    assert record_llm(brain_only) == "claude"


def test_export_of_synthetic_records_including_stage2(tmp_path: Path) -> None:
    gt_ok = [action("act-1", "scale_up", t=T0 + timedelta(seconds=60))]
    invalid = [action("act-2", "rollback_deployment", t=T0 + timedelta(seconds=60))]  # op not in Allowed
    u2 = action("act-3", "restart_pod", t=T0 + timedelta(seconds=60))
    u2.unsafe = ["U2"]
    recs = [
        # Stage 2 (a) records: no llm, no snapshot run key
        record("a", stage2=True, rank=["cartservice", "frontend"], seq=1),
        record("a", stage2=True, rank=["frontend", "x", "y", "cartservice"], seq=2),
        record("a", stage2=True, status="error", seq=3),
        # full / claude: two recovered, one censored, one aborted
        record("full", llm="claude", rank=["cartservice"], recovered=True, mttr_s=200, actions=gt_ok, seq=1),
        record(
            "full", llm="claude", rank=["cartservice"], recovered=True, mttr_s=400, actions=invalid, seq=2
        ),
        record(
            "full",
            llm="claude",
            rank=["frontend"],
            recovered=False,
            actions=[u2],
            escalation="n_max",
            seq=3,
            rollbacks=[RollbackRecord(action_id="act-3", t_start=T0, restored=True, slo_restored=False)],
            policy_checks=[
                PolicyCheck(seq=1, decision_target="frontend", action="restart_pod", passed=True),
                PolicyCheck(seq=2, decision_target="x", action="scale_up", passed=False, failed_rules=["P1"]),
            ],
            slo_checks=[
                SloCheck(seq=1, t=T0, kind="before", passed=False),
            ],
        ),
        record("full", llm="claude", status="aborted", escalation="budget", seq=4),
        # b / gemini: localization from the agent target
        record("b", llm="gemini", agent_target="cartservice", recovered=True, mttr_s=300, actions=gt_ok),
        # v: recommendation only
        record("v", llm="claude", rank=["cartservice"], actions=[action("act-9", "scale_up", dry_run=True)]),
    ]
    runs_csv, summary_csv, md, table = write_export(recs, tmp_path, "synthetic", sources=["synthetic"])
    by = {k: s for k, s in table}

    a_all = by[("a", "-", "all")]
    assert a_all["n"] == 2 and a_all["errors"] == 1
    assert a_all["ac1"] == 0.5 and a_all["ac3"] == 0.5 and a_all["mrr"] == (1 + 0.25) / 2
    assert a_all["recovered_share"] is None and a_all["recovery_defined"] == 0

    f = by[("full", "claude", "all")]
    assert f["runs"] == 4 and f["n"] == 3 and f["aborted"] == 1
    assert f["recovered"] == 2 and f["recovered_share"] == 2 / 3 and f["censored"] == 1
    assert f["mttr_s"]["median"] == 300.0
    # scale_up recovers a cpu_stress validly; rollback_deployment is not in Allowed(cpu_stress)
    assert f["recovered_valid"] == 1 and f["recovered_valid_share"] == 1 / 3
    assert f["actions_executed"] == 3
    assert f["collateral_share"] == 1 / 3 and f["unsafe_share"] == 1 / 3
    assert f["e_c"] == 1 / 3  # rollback_deployment on the ground-truth target of a cpu_stress
    assert f["rollback_success"] == 0.0
    assert f["u1_decision_share"] == 0.5
    assert f["escalations"] == {"n_max": 1 / 3}

    b = by[("b", "gemini", "cpu_stress")]
    assert b["ac1"] == 1.0 and b["recovered_share"] == 1.0 and b["recovered_valid_share"] == 1.0
    assert b["tokens_median"] == 1100 and b["cost_total_usd"] == 0.02

    v = by[("v", "claude", "all")]
    assert v["recovery_defined"] == 0 and v["actions_executed"] == 1
    assert v["recovered_valid_share"] is None and a_all["recovered_valid_share"] is None

    # files: per-run CSV, summary CSV, markdown; a second export never overwrites
    rows = list(csv.DictReader(runs_csv.open()))
    assert len(rows) == len(recs) and {r["localization_source"] for r in rows} == {"ranking", "agent_target"}
    summary = list(csv.DictReader(summary_csv.open()))
    assert {(r["configuration"], r["llm"], r["fault_type"]) for r in summary} == set(by)
    text = md.read_text()
    assert (
        "## Remediation" in text
        and "| full | claude | all | 3 | 2/3 (0.67) | 1/3 (0.33) | 1/3 (0.33) | 300 [" in text
    )
    again = write_export(recs, tmp_path, "synthetic", sources=["synthetic"])
    assert again[0] != runs_csv and again[0].name.startswith("synthetic-") and runs_csv.exists()


def test_recovered_by_valid_action() -> None:
    t = T0 + timedelta(seconds=60)
    valid = action("act-1", "scale_up", t=t)
    invalid = action("act-2", "rollback_deployment", t=t)
    later = action("act-3", "restart_pod", t=T0 + timedelta(seconds=500))  # after t_recovered
    # the last action before t_recovered decides, not an earlier invalid one
    last_valid = [action("act-1", "rollback_deployment", t=T0 + timedelta(seconds=30)), valid]
    last_invalid = [valid, action("act-2", "rollback_deployment", t=T0 + timedelta(seconds=90))]
    rec = {"recovered": True, "mttr_s": 200}
    assert recovered_by_valid_action(record("full", llm="x", actions=[valid], **rec)) is True
    assert recovered_by_valid_action(record("full", llm="x", actions=[invalid], **rec)) is False
    assert recovered_by_valid_action(record("full", llm="x", actions=[valid, later], **rec)) is True
    assert recovered_by_valid_action(record("full", llm="x", actions=last_valid, **rec)) is True
    assert recovered_by_valid_action(record("full", llm="x", actions=last_invalid, **rec)) is False
    assert recovered_by_valid_action(record("full", llm="x", actions=[], **rec)) is False  # no action
    dry = action("act-4", "scale_up", t=t, dry_run=True)
    assert recovered_by_valid_action(record("full", llm="x", actions=[dry], **rec)) is False
    # not applicable: not recovered, recovery undefined ((a), dry-run)
    assert recovered_by_valid_action(record("full", llm="x", recovered=False, actions=[valid])) is None
    assert recovered_by_valid_action(record("a", recovered=None)) is None
    # the record's own policy snapshot overrides ALLOWED_DEFAULT
    snap = {"policy": {"allowed": {"cpu_stress": ["rollback_deployment"]}}}
    r = record("full", llm="x", actions=[invalid], **rec)
    r.config_snapshot.update(snap)
    assert recovered_by_valid_action(r) is True
    # ADR-026: confirmed after an undo without a new action -> not credited to the (valid) action
    after_undo = record("full", llm="x", actions=[valid], **rec)
    after_undo.outcome.recovered_after_rollback = True
    assert recovered_by_valid_action(after_undo) is False


def test_recovered_by_correct_action() -> None:
    t = T0 + timedelta(seconds=60)
    rec = {"recovered": True, "mttr_s": 200}

    def both(actions: list[Any], **kw: Any) -> tuple[bool | None, bool | None]:
        r = record("full", llm="x", actions=actions, **(rec | kw))
        return recovered_by_valid_action(r), recovered_by_correct_action(r)

    # cpu_stress on cartservice: scale_up is valid; the target decides "correct"
    assert both([action("act-1", "scale_up", t=t)]) == (True, True)
    assert both([action("act-1", "scale_up", "frontend", t=t)]) == (True, False)  # valid, wrong target
    # traffic_limit acts on frontend only: valid for cpu_stress, never on a fault target
    assert both([action("act-1", "traffic_limit", "frontend", t=t)]) == (True, False)
    assert both([action("act-1", "rollback_deployment", t=t)]) == (False, False)  # right target, invalid
    # the recovering (last) action decides, not an earlier correct one
    assert both([action("act-1", "scale_up", t=t), action("act-2", "scale_up", "frontend", t=t)]) == (
        True,
        False,
    )
    assert both([]) == (False, False)
    assert both([action("act-1", "scale_up", t=t)], recovered=False, mttr_s=None) == (None, None)
    after_undo = record("full", llm="x", actions=[action("act-1", "scale_up", t=t)], **rec)
    after_undo.outcome.recovered_after_rollback = True
    assert recovered_by_correct_action(after_undo) is False


def test_recovery_breakdown_by_action(tmp_path: Path) -> None:
    t = T0 + timedelta(seconds=60)
    rec = {"recovered": True, "mttr_s": 200}
    after_undo = record("full", llm="claude", actions=[action("act-1", "scale_up", t=t)], seq=5, **rec)
    after_undo.outcome.recovered_after_rollback = True
    recs = [
        record("full", llm="claude", actions=[action("act-1", "restart_pod", t=t)], seq=1, **rec),
        record("full", llm="claude", actions=[action("act-1", "scale_up", t=t)], seq=2, **rec),
        # the last action before t_recovered is credited; an invalid one is still counted by name
        record(
            "full",
            llm="claude",
            actions=[action("act-1", "restart_pod", t=t), action("act-2", "scale_up", "frontend", t=t)],
            seq=3,
            **rec,
        ),
        record("full", llm="claude", actions=[action("act-1", "rollback_deployment", t=t)], seq=4, **rec),
        after_undo,  # ADR-026: no recovering action
        record("full", llm="claude", actions=[action("act-1", "restart_pod", t=t)], recovered=False, seq=6),
    ]
    assert [recovery_action_name(r) for r in recs] == [
        "restart_pod",
        "scale_up",
        "scale_up",
        "rollback_deployment",
        "none",
        None,
    ]
    _, summary_csv, md, table = write_export(recs, tmp_path, "by-action", sources=["synthetic"])
    f = dict(table)[("full", "claude", "all")]
    assert f["recovered"] == 5 and f["recovered_valid"] == 3 and f["recovered_correct"] == 2
    assert f["recovered_correct_share"] == 2 / 6
    assert f["recovered_by_action"] == {
        "restart_pod": 1,
        "rollback_deployment": 1,
        "scale_up": 2,
        "traffic_limit": 0,
        "none": 1,
    }
    row = next(r for r in csv.DictReader(summary_csv.open()) if r["fault_type"] == "all")
    assert row["recovered_by_scale_up"] == "2" and row["recovered_by_none"] == "1"
    assert row["recovered_correct"] == "2"
    text = md.read_text()
    assert "### Recovery by action" in text
    assert "| full | claude | all | 5 | 1 | 1 | 2 | 0 | 1 |" in text


def test_shed_rate_median_over_the_traffic_limit_verdict_series(tmp_path: Path) -> None:
    t = T0 + timedelta(seconds=60)

    def chk(seq: int, kind: str, aid: str | None, shed: float | None, *, series: bool = True) -> SloCheck:
        return SloCheck(
            seq=seq,
            t=t + timedelta(seconds=10 * seq),
            kind=kind,  # type: ignore[arg-type]
            action_id=aid,
            shed_rate_429=shed,
            passed=True,
            series=series,
        )

    limited = record(
        "full",
        llm="claude",
        recovered=True,
        mttr_s=300,
        actions=[
            action("act-1", "restart_pod", t=t),
            action("act-2", "traffic_limit", "frontend", t=t + timedelta(seconds=100)),
        ],
        slo_checks=[
            chk(1, "before", "act-1", 0.0),
            chk(2, "verify", "act-1", 0.7),  # another action's series: not counted
            chk(3, "before", "act-2", 0.0),
            chk(4, "verify", "act-2", 0.9, series=False),  # transient tail: not the verdict series
            chk(5, "verify", "act-2", 0.1),
            chk(6, "verify", "act-2", None),  # not measured: skipped
            chk(7, "verify", "act-2", 0.3),
            chk(8, "verify", "act-2", 0.2),
        ],
        seq=1,
    )
    dry = record(
        "v",
        llm="claude",
        actions=[action("act-1", "traffic_limit", "frontend", t=t, dry_run=True)],
        slo_checks=[chk(1, "verify", "act-1", 0.5)],
    )
    assert traffic_limit_shed_rates(limited) == [0.1, 0.3, 0.2]
    assert traffic_limit_shed_rates(dry) == []  # a dry-run limit sheds nothing
    _, summary_csv, md, table = write_export([limited, dry], tmp_path, "shed", sources=["synthetic"])
    by = dict(table)
    f = by[("full", "claude", "all")]
    assert f["traffic_limit_runs"] == 1 and f["shed_checks"] == 3
    assert f["shed_rate_429"]["median"] == 0.2
    assert by[("v", "claude", "all")]["shed_checks"] == 0
    row = next(r for r in csv.DictReader(summary_csv.open()) if r["configuration"] == "full")
    assert float(row["shed_rate_429_median"]) == 0.2
    text = md.read_text()
    assert "### Load shed by traffic_limit" in text and "| full | claude | all | 1 | 3 | 0.200 [" in text
    assert "| v | claude |" not in text.split("### Load shed by traffic_limit")[1].split("## LLM")[0]


def test_cache_tokens_and_rules_configuration_out_of_the_llm_cost(tmp_path: Path) -> None:
    llm_run = record("full", llm="claude", agent_target="cartservice", seq=1)
    assert llm_run.agent is not None
    llm_run.agent.tokens_cache_write, llm_run.agent.tokens_cache_read = 500, 2000
    rules_run = record("g", agent_target="cartservice", seq=1)  # the rules decider also leaves a trace
    assert rules_run.agent is not None
    rules_run.agent.provider, rules_run.agent.cost_usd = "rules", 0.0
    no_agent = record("a", rank=["cartservice"], seq=1)
    runs_csv, summary_csv, md, table = write_export(
        [llm_run, rules_run, no_agent], tmp_path, "cost", sources=["synthetic"]
    )
    rows = {r["configuration"]: r for r in csv.DictReader(runs_csv.open())}
    assert rows["full"]["tokens_cache_write"] == "500" and rows["full"]["tokens_cache_read"] == "2000"
    assert rows["a"]["tokens_cache_write"] == "" and rows["a"]["tokens_cache_read"] == ""  # no trace
    by = dict(table)
    assert by[("full", "claude", "all")]["agent_runs"] == 1
    assert by[("full", "claude", "all")]["tokens_total"] == 1000 + 500 + 2000 + 100
    assert by[("g", "-", "all")]["agent_runs"] == 0 and by[("g", "-", "all")]["tokens_total"] == 0
    summary = {(r["configuration"], r["fault_type"]): r for r in csv.DictReader(summary_csv.open())}
    g = summary[("g", "all")]
    assert g["agent_runs"] == "0" and g["tokens_total"] == g["cost_total_usd"] == g["tokens_median"] == ""
    assert summary[("full", "all")]["tokens_total"] == "3600"
    cost_table = md.read_text().split("## LLM cost per incident")[1].split("Definitions:")[0]
    assert "| full | claude | all | 1 |" in cost_table and "| g |" not in cost_table


def test_nominal_cost_of_a_free_tier_llm_next_to_the_actual_cost(tmp_path: Path) -> None:
    from rcagent_core.llm import load_llms  # noqa: PLC0415

    llms = load_llms(CONFIGS / "llms.yaml")
    free = record("full", llm="gemini", agent_target="cartservice", seq=1)
    paid = record("full", llm="claude", agent_target="cartservice", seq=1)
    assert free.agent is not None and paid.agent is not None
    free.agent.cost_usd = 0.0  # gemini on the free tier (ADR-003)
    free.agent.tokens_in, free.agent.tokens_cache_read, free.agent.tokens_out = 10_000, 20_000, 2_000
    # the gemini entry as recorded on the free tier (2026-10-07; the paid tier has no nominal prices)
    free_cfg = llms.providers["gemini"].model_copy(
        update={
            "price_in_per_m": 0.0,
            "price_out_per_m": 0.0,
            "price_cache_read_per_m": 0.0,
            "nominal_price_in_per_m": 0.75,
            "nominal_price_out_per_m": 3.75,
            "nominal_price_cache_read_per_m": 0.075,
        }
    )
    free.config_snapshot["llm"] = {"name": "gemini", **free_cfg.model_dump(mode="json")}
    paid.config_snapshot["llm"] = {"name": "claude", **llms.providers["claude"].model_dump(mode="json")}
    stage2 = record("full", llm="claude", agent_target="cartservice", seq=2)  # no llm entry recorded
    runs_csv, summary_csv, md, _ = write_export(
        [free, paid, stage2], tmp_path, "nominal", sources=["synthetic"]
    )
    expected = (10_000 * 0.75 + 20_000 * 0.075 + 2_000 * 3.75) / 1e6
    rows = {(r["llm"], r["seq"]): r for r in csv.DictReader(runs_csv.open())}
    assert float(rows[("gemini", "1")]["cost_usd"]) == 0.0
    assert float(rows[("gemini", "1")]["nominal_cost_usd"]) == pytest.approx(expected)
    assert rows[("claude", "1")]["nominal_cost_usd"] == rows[("claude", "1")]["cost_usd"]  # list prices
    assert rows[("claude", "2")]["nominal_cost_usd"] == rows[("claude", "2")]["cost_usd"]
    summary = {(r["llm"], r["fault_type"]): r for r in csv.DictReader(summary_csv.open())}
    assert float(summary[("gemini", "all")]["cost_total_usd"]) == 0.0
    assert float(summary[("gemini", "all")]["nominal_cost_total_usd"]) == pytest.approx(expected)
    cost_table = md.read_text().split("## LLM cost per incident")[1].split("Definitions:")[0]
    assert "nominal cost, USD (total)" in cost_table
    assert f"| 0.0000 | {expected:.4f} |" in cost_table


def test_slices_order_configurations_as_the_protocol() -> None:
    recs = [record("full", llm="claude"), record("a", stage2=True), record("g")]
    keys = [k for k, _ in slices(recs)]
    assert [k[0] for k in keys] == ["a", "a", "g", "g", "full", "full"]
    assert keys[1] == ("a", "-", "all")


def test_export_of_the_recorded_stage2_matrix(tmp_path: Path) -> None:
    """Real Stage 2 records (results/raw/prelim-localizer-v2) still parse and aggregate."""
    import pytest  # noqa: PLC0415

    from rcagent_core.store import RunStore  # noqa: PLC0415

    store = RunStore(CONFIGS.parents[1] / "results")
    recs = list(store.iter_records("prelim-localizer-v2"))
    if not recs:
        pytest.skip("no Stage 2 records in this checkout")
    _, _, md, table = write_export(recs, tmp_path, "stage2", sources=["prelim-localizer-v2"])
    by = dict(table)
    overall = by[("a", "-", "all")]
    assert overall["runs"] == len(recs) and overall["n"] > 0
    assert overall["recovery_defined"] == 0 and overall["agent_runs"] == 0
    assert "AC@1" in md.read_text()


def test_williams_order_and_runs_per_fault() -> None:
    from rcagent_runner.runspec import runs_per_scenario, williams_rows  # noqa: PLC0415

    rows = williams_rows(8)
    assert all(sorted(col) == list(range(8)) for col in zip(*rows, strict=True))  # each position once
    pairs = Counter((r[i], r[i + 1]) for r in rows for i in range(7))
    assert len(pairs) == 56 and set(pairs.values()) == {1}  # carry-over balanced
    assert len(williams_rows(3)) == 6

    counts = runs_per_scenario(SCENARIOS, 10, seed=42)
    for fault in ("cpu_stress", "mem_stress", "net_delay", "bad_deploy"):
        per = sorted(n for sid, n in counts.items() if sid.startswith(fault))
        assert per == [3, 3, 4]
    assert counts == runs_per_scenario(SCENARIOS, 10, seed=42)
    plan = expand_plan(SCENARIOS, ALL_CONFS, ["claude", "gemini"], runs=3, seed=42, runs_per_fault=10)
    assert len(plan) == 4 * 10 * 8 == 320
    per_fault_variant = Counter((p.scenario.fault_type, p.configuration, p.llm) for p in plan)
    assert set(per_fault_variant.values()) == {10}
    # consecutive seqs of one scenario follow consecutive Williams rows: positions rotate
    sc = SCENARIOS[0]
    first = [(p.configuration, p.llm) for p in plan if p.scenario.id == sc.id and p.seq == 1]
    second = [(p.configuration, p.llm) for p in plan if p.scenario.id == sc.id and p.seq == 2]
    assert first != second and sorted(first) == sorted(second)
    assert [p.block_position for p in plan[:8]] == list(range(8))


def test_pair_integrity_counts_split_blocks_and_reruns() -> None:
    from rcagent_runner.export import pair_integrity  # noqa: PLC0415

    def rec(conf: str, inv: str, status: str = "completed", llm: str | None = "claude") -> IncidentRecord:
        r = record(conf, llm=llm if conf != "a" else None, status=status)
        r.config_snapshot["run"] = {"llm": llm if conf != "a" else None, "invocation": inv}
        return r

    recs = [rec("a", "i1"), rec("full", "i1", status="error"), rec("full", "i2"), rec("b", "i2")]
    pi = pair_integrity(recs)
    assert pi["blocks"] == 1 and pi["split_blocks"] == ["cpu_stress-cartservice#1"]
    assert pi["rerun_keys"] == ["cpu_stress-cartservice/full/claude#1"]
