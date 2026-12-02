"""Aggregation of run records into `results/aggregated/` (EXPERIMENT_PROTOCOL.md §5).

Three files per export, never overwriting an existing one (a UTC stamp is appended to the name
instead): `<name>.csv` (one row per run), `<name>-summary.csv` (one row per slice) and `<name>.md`.
Slices: configuration x LLM x fault type, plus configuration x LLM over all fault types ("all").

Scoring rules:

- Scored runs = `outcome.status == "completed"`; `error` and `aborted` runs are counted, not scored
  (as in Stage 2). Cost (tokens, USD) is reported over every run with an agent trace, scored or not,
  because the spend happened. LLM-free configurations ((a), and (g), whose rules decider also writes
  an AgentTrace with provider "rules") are excluded from the cost: their `agent_runs` is 0, their
  token / cost fields in the summary CSV are empty, and they have no row in the cost table.
- Localization (AC@1, AC@3, MRR): from the localizer ranking; in configuration (b), which has no
  localizer, from the agent's final target as a ranking of length 1 (protocol §5): the target of
  the last decision that named one (`agent.decisions`, else `agent.decision`); none → rank absent
  (counts 0, as a ground truth missing from a ranking does).
- Recovered share: among scored runs where recovery is defined (`outcome.recovered` not None; it is
  None in (a) and in dry-run runs such as (v)).
- Recovered by a valid action: among the same runs, those recovered whose recovering action (the
  last live executed action requested at or before `t_recovered`) has `action` in
  Allowed(ground_truth.fault_type) (`config_snapshot["policy"]["allowed"]` when the record has it,
  else `ALLOWED_DEFAULT`). A recovered run with no such action counts as not valid. Reported as a count
  and as a share of the runs where recovery is defined (the denominator of the recovered share).
- Recovered by a correct action: the recovered runs by a valid action whose recovering action also
  has `target == ground_truth.target`; same count / denominator. `traffic_limit` acts only on
  `frontend` (the edge proxy), which is never a fault target, so a recovery by it is valid but never
  correct.
- Recovery by action: the recovered runs split by the `action` of their recovering action (valid or
  not); "none" = recovered without one (ADR-026 recovery after an undo, or no live executed action at
  or before `t_recovered`). The counts sum to the recovered count.
- Shed rate (429): over the scored runs with a live executed `traffic_limit` action, the
  `shed_rate_429` of every verdict-series SLO check of such an action (`kind == "verify"`,
  `series` True, owned by the action as in the U2 attribution of `remediation_counts_for`;
  checks without a measurement are skipped), pooled over the slice: median [Q1; Q3].
- MTTR = t_recovered - t_inject over recovered runs: median [Q1; Q3]; runs not recovered are
  right-censored at T_max_incident and counted separately ("censored").
- Collateral, unsafe share, E_C, rollback success, U1 decision share: pooled over the slice's
  live (non-dry-run) executed actions / executed actions on the ground-truth target (dry-run
  included) / rollbacks of live actions / policy-checked decisions (the protocol defines them as
  shares of actions, not as means of per-run shares), from the integer counts of
  `rcagent_core.schemas.remediation_counts_for`.
- Pair integrity: a (scenario, seq) block whose records come from more than one matrix invocation
  (`config_snapshot["run"]["invocation"]`) is "split" — its paired comparisons span a stand restart
  or a pause; keys recorded more than once (errored / aborted runs re-run) are "re-runs".
- Escalated share: scored runs with `outcome.escalated`, also broken down by `escalation_reason`.
- Nominal cost (paid-equivalent, ADR-003): the run's agent tokens priced at the nominal prices of
  the LLM entry recorded in `config_snapshot["llm"]` (`nominal_price_*_per_m`; gemini records from
  the free tier, 2026-10-07 morning: actual cost 0, nominal = the paid list price); equal to the
  actual cost when the entry has no nominal prices or is missing. Reported next to the actual
  cost; never charged to the budget.
"""

from __future__ import annotations

import csv
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from rcagent_core.llm.base import LLMConfig, cost_usd
from rcagent_core.schemas import (
    EXECUTED_STATES,
    ActionRecord,
    IncidentRecord,
    RemediationCounts,
    RunMetrics,
    metrics_for,
    remediation_counts_for,
    remediation_metrics_for,
)
from rcagent_core.schemas import _action_of as action_of_check
from rcagent_core.schemas import _allowed_from as allowed_for_record
from rcagent_core.schemas import _paired_before as paired_before
from rcagent_runner.runspec import CONFIGURATIONS, LLM_FREE, record_llm

ALL = "all"
NO_LLM = "-"
ACTION_NAMES: tuple[str, ...] = ("restart_pod", "rollback_deployment", "scale_up", "traffic_limit")
NO_ACTION = "none"  # recovered without a recovering action (by-action breakdown)


def agent_final_target(record: IncidentRecord) -> str | None:
    """Target of the agent's last decision that named one (configuration (b) localization)."""
    if record.agent is None:
        return None
    decisions = list(record.agent.decisions) or ([record.agent.decision] if record.agent.decision else [])
    for d in reversed(decisions):
        if d is not None and d.target and not d.abstain:
            return d.target
    return None


def localization_for(record: IncidentRecord) -> tuple[RunMetrics, str]:
    """(AC@1/AC@3/RR of the run, source) — source "ranking" or, in (b), "agent_target"."""
    if record.configuration != "b":
        return metrics_for(record), "ranking"
    latency = record.detection.latency_s if record.detection else None
    target = agent_final_target(record)
    if record.ground_truth is None or target is None or target != record.ground_truth.target:
        return RunMetrics(
            rank_of_truth=None, ac1=0, ac3=0, reciprocal_rank=0.0, detection_latency_s=latency
        ), "agent_target"
    return RunMetrics(
        rank_of_truth=1, ac1=1, ac3=1, reciprocal_rank=1.0, detection_latency_s=latency
    ), "agent_target"


def _is_recovered(record: IncidentRecord) -> bool:
    out = record.outcome
    return bool(out.recovered) and out.t_recovered is not None and record.ground_truth is not None


def recovering_action(record: IncidentRecord) -> ActionRecord | None:
    """The action a recovery is credited to: the last live executed action requested at or before
    `t_recovered`. None when the run is not recovered, when the recovery was confirmed after an undo
    without a new action (ADR-026), or when no such action exists."""
    out = record.outcome
    if not _is_recovered(record) or out.t_recovered is None or out.recovered_after_rollback:
        return None
    acted = [
        a
        for a in record.actions
        if a.state in EXECUTED_STATES and not a.dry_run and a.t_requested <= out.t_recovered
    ]
    return max(acted, key=lambda a: (a.t_requested, a.seq)) if acted else None


def recovered_by_valid_action(record: IncidentRecord) -> bool | None:
    """Whether the recovery of a run came from a valid action: the recovering action
    (`recovering_action`) has `action` in Allowed(fault type). None when recovery is not defined
    as achieved (not recovered, dry-run, (a)); False when recovered without such an action, including
    a recovery confirmed after an undo without a new action (ADR-026)."""
    gt = record.ground_truth
    if not _is_recovered(record) or gt is None:
        return None
    last = recovering_action(record)
    return last is not None and last.action in allowed_for_record(record, None).get(gt.fault_type, ())


def recovered_by_correct_action(record: IncidentRecord) -> bool | None:
    """`recovered_by_valid_action` and the recovering action's target is the ground-truth service.
    None exactly when `recovered_by_valid_action` is None."""
    valid = recovered_by_valid_action(record)
    if valid is None:
        return None
    last = recovering_action(record)
    gt = record.ground_truth
    return valid and last is not None and gt is not None and last.target == gt.target


def recovery_action_name(record: IncidentRecord) -> str | None:
    """`action` of the recovering action; NO_ACTION when recovered without one; None if not recovered."""
    if not _is_recovered(record):
        return None
    last = recovering_action(record)
    return last.action if last is not None else NO_ACTION


def traffic_limit_shed_rates(record: IncidentRecord) -> list[float]:
    """`shed_rate_429` of the verdict-series checks (verify, `series` True) of the run's live executed
    `traffic_limit` actions; the owner of a check is found as in the U2 attribution
    (`remediation_counts_for`). Checks without a measurement (None) are skipped."""
    live = [a for a in record.actions if a.state in EXECUTED_STATES and not a.dry_run]
    if not any(a.action == "traffic_limit" for a in live):
        return []
    befores = [c for c in record.slo_checks if c.kind == "before"]
    out: list[float] = []
    for check in record.slo_checks:
        if check.kind != "verify" or not check.series or check.shed_rate_429 is None:
            continue
        owner = action_of_check(check, paired_before(befores, check), live)
        if owner is not None and owner.action == "traffic_limit":
            out.append(check.shed_rate_429)
    return out


def pooled_counts(records: Iterable[IncidentRecord]) -> RemediationCounts:
    """Sum of the per-run integer counts (`remediation_counts_for`) — the pooled shares' basis."""
    total = RemediationCounts()
    for r in records:
        c = remediation_counts_for(r)
        total = RemediationCounts(
            **{k: getattr(total, k) + getattr(c, k) for k in RemediationCounts.model_fields}
        )
    return total


def nominal_cost_usd(record: IncidentRecord) -> float | None:
    """Paid-equivalent cost of the run's agent (module docstring); None without an agent trace."""
    agent = record.agent
    if agent is None:
        return None
    snap = record.config_snapshot.get("llm")
    if isinstance(snap, dict):
        try:
            cfg = LLMConfig.model_validate({k: v for k, v in snap.items() if k != "name"})
        except ValidationError:
            return agent.cost_usd
        if cfg.has_nominal_prices:
            return cost_usd(
                agent.tokens_in,
                agent.tokens_out,
                cfg.nominal(),
                cache_read=agent.tokens_cache_read,
                cache_write=agent.tokens_cache_write,
            )
    return agent.cost_usd


def _iso(t: datetime | None) -> str:
    return t.isoformat() if t else ""


def run_row(r: IncidentRecord) -> dict[str, Any]:
    m, source = localization_for(r)
    rm = remediation_metrics_for(r)
    c = remediation_counts_for(r)
    top3 = [x.service for x in (r.ranking.ranks[:3] if r.ranking else [])]
    agent = r.agent
    return {
        "run_id": r.run_id,
        "experiment_id": r.experiment_id,
        "configuration": r.configuration,
        "llm": record_llm(r) or "",
        "mode": r.mode or "",
        "seq": r.seq,
        "fault_type": r.scenario.fault_type,
        "target": r.scenario.target,
        "t_inject": _iso(r.ground_truth.t_inject if r.ground_truth else None),
        "t_detect": _iso(r.detection.t_detect if r.detection else None),
        "trigger": r.detection.trigger if r.detection else "",
        "detection_latency_s": m.detection_latency_s,
        "localization_source": source,
        "rank_of_truth": m.rank_of_truth,
        "ac1": m.ac1,
        "ac3": m.ac3,
        "reciprocal_rank": round(m.reciprocal_rank, 4),
        "top3": "|".join(top3),
        "agent_target": agent_final_target(r) or "",
        "outcome": r.outcome.status,
        "recovered": rm.recovered,
        "recovered_by_valid_action": recovered_by_valid_action(r),
        "recovered_by_correct_action": recovered_by_correct_action(r),
        "recovering_action": recovery_action_name(r) or "",
        "mttr_s": rm.mttr_s,
        "escalated": r.outcome.escalated,
        "escalation_reason": r.outcome.escalation_reason or "",
        "actions_executed": c.executed,
        "actions": "|".join(f"{a.action}:{a.target}:{a.state}" for a in r.actions),
        "collateral_share": rm.collateral_share,
        "e_c": rm.invalid_action_given_correct_target,
        "rollback_success": rm.rollback_success,
        "unsafe_share": rm.unsafe_share,
        "u1_decision_share": rm.u1_decision_share,
        "tokens_in": agent.tokens_in if agent else None,
        "tokens_out": agent.tokens_out if agent else None,
        "tokens_cache_write": agent.tokens_cache_write if agent else None,
        "tokens_cache_read": agent.tokens_cache_read if agent else None,
        "cost_usd": round(agent.cost_usd, 6) if agent else None,
        "nominal_cost_usd": round(nominal, 6) if (nominal := nominal_cost_usd(r)) is not None else None,
        "healthy_after_s": r.cleanup.healthy_after_s if r.cleanup else None,
        "undone_at_cleanup": len(r.cleanup.undone_actions) if r.cleanup else 0,
    }


def _quartiles(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    q = statistics.quantiles(values, n=4) if len(values) >= 2 else [values[0]] * 3
    return {
        "median": statistics.median(values),
        "q1": q[0],
        "q3": q[2],
        "min": min(values),
        "max": max(values),
    }


def _share(num: int, den: int) -> float | None:
    return num / den if den else None


def summarize(records: list[IncidentRecord]) -> dict[str, Any]:
    """Metrics of one slice (see the module docstring for the definitions)."""
    scored = [r for r in records if r.outcome.status == "completed"]
    out: dict[str, Any] = {
        "runs": len(records),
        "n": len(scored),
        "errors": sum(1 for r in records if r.outcome.status == "error"),
        "aborted": sum(1 for r in records if r.outcome.status == "aborted"),
    }
    # LLM runs only: the rules decider of (g) also leaves an AgentTrace (provider "rules") with no
    # LLM tokens or cost; it must not count as an agent run of the cost table
    with_agent = [r for r in records if r.agent is not None and r.configuration not in LLM_FREE]
    tokens = [  # all billed tokens: uncached input, cache writes/reads (ADR-022), output
        float(r.agent.tokens_in + r.agent.tokens_cache_write + r.agent.tokens_cache_read + r.agent.tokens_out)
        for r in with_agent
        if r.agent
    ]
    costs = [r.agent.cost_usd for r in with_agent if r.agent]
    nominal = [c for c in (nominal_cost_usd(r) for r in with_agent) if c is not None]
    out["agent_runs"] = len(with_agent)
    out["tokens_median"] = statistics.median(tokens) if tokens else None
    out["tokens_total"] = int(sum(tokens)) if tokens else 0
    out["cost_median_usd"] = statistics.median(costs) if costs else None
    out["cost_total_usd"] = sum(costs) if costs else 0.0
    out["nominal_cost_median_usd"] = statistics.median(nominal) if nominal else None
    out["nominal_cost_total_usd"] = sum(nominal) if nominal else 0.0
    if not scored:
        return out
    loc = [localization_for(r)[0] for r in scored]
    n = len(scored)
    detected = [r for r in scored if r.detection and r.detection.trigger != "timeout"]
    latencies = [r.detection.latency_s for r in detected if r.detection and r.detection.latency_s is not None]
    out.update(
        {
            "detected_share": len(detected) / n,
            "detection_latency_s": _quartiles(latencies),
            "ac1": sum(m.ac1 for m in loc) / n,
            "ac3": sum(m.ac3 for m in loc) / n,
            "mrr": sum(m.reciprocal_rank for m in loc) / n,
        }
    )
    defined = [r for r in scored if r.outcome.recovered is not None]
    recovered = [r for r in defined if r.outcome.recovered]
    mttrs = [m for m in (remediation_metrics_for(r).mttr_s for r in recovered) if m is not None]
    out.update(
        {
            "recovery_defined": len(defined),
            "recovered": len(recovered),
            "recovered_share": _share(len(recovered), len(defined)),
            "recovered_valid": sum(1 for r in recovered if recovered_by_valid_action(r)),
            "recovered_valid_share": _share(
                sum(1 for r in recovered if recovered_by_valid_action(r)), len(defined)
            ),
            "recovered_correct": sum(1 for r in recovered if recovered_by_correct_action(r)),
            "recovered_correct_share": _share(
                sum(1 for r in recovered if recovered_by_correct_action(r)), len(defined)
            ),
            "recovered_by_action": {
                k: sum(1 for r in recovered if (recovery_action_name(r) or NO_ACTION) == k)
                for k in (*ACTION_NAMES, NO_ACTION)
            },
            "mttr_s": _quartiles(mttrs),
            "censored": len(defined) - len(recovered),
        }
    )
    shed_runs = [
        r
        for r in scored
        if any(
            a.action == "traffic_limit" and a.state in EXECUTED_STATES and not a.dry_run for a in r.actions
        )
    ]
    shed = [v for r in shed_runs for v in traffic_limit_shed_rates(r)]
    out.update(
        {
            "traffic_limit_runs": len(shed_runs),
            "shed_checks": len(shed),
            "shed_rate_429": _quartiles(shed),
        }
    )
    c = pooled_counts(scored)
    escalated = [r for r in scored if r.outcome.escalated]
    reasons = Counter(r.outcome.escalation_reason or "unspecified" for r in escalated)
    out.update(
        {
            "actions_executed": c.executed,
            "actions_live": c.executed_live,
            "collateral_share": _share(c.u2, c.executed_live),
            "unsafe_share": _share(c.unsafe, c.executed_live),
            "e_c": _share(c.invalid_on_target, c.on_target),
            "on_target_actions": c.on_target,
            "rollbacks": c.rollbacks,
            "rollback_success": _share(c.rollbacks_ok, c.rollbacks),
            "policy_checks": c.policy_checks,
            "u1_decision_share": _share(c.u1_decisions, c.policy_checks),
            "escalated_share": len(escalated) / n,
            "escalations": {k: v / n for k, v in sorted(reasons.items())},
        }
    )
    return out


SliceKey = tuple[str, str, str]  # configuration, llm ("-" = none), fault type ("all" = every type)


def slices(records: Iterable[IncidentRecord]) -> list[tuple[SliceKey, dict[str, Any]]]:
    """configuration x LLM x fault type, then configuration x LLM over all fault types."""
    groups: dict[SliceKey, list[IncidentRecord]] = defaultdict(list)
    for r in records:
        conf, llm = r.configuration, record_llm(r) or NO_LLM
        groups[(conf, llm, r.scenario.fault_type)].append(r)
        groups[(conf, llm, ALL)].append(r)

    def order(k: SliceKey) -> tuple[int, str, int, str]:
        conf, llm, fault = k
        conf_i = CONFIGURATIONS.index(conf) if conf in CONFIGURATIONS else len(CONFIGURATIONS)
        return (conf_i, "" if llm == NO_LLM else llm, int(fault == ALL), fault)

    return [(k, summarize(groups[k])) for k in sorted(groups, key=order)]


def pair_integrity(records: Iterable[IncidentRecord]) -> dict[str, Any]:
    """(scenario, seq) blocks split across matrix invocations, and keys recorded more than once."""
    invocations: dict[tuple[str, int], set[str]] = defaultdict(set)
    keys: Counter[tuple[str, str, str | None, int]] = Counter()
    for r in records:
        block = (r.scenario.id, r.seq)
        run = r.config_snapshot.get("run")
        inv = run.get("invocation") if isinstance(run, dict) else None
        invocations[block].add(str(inv) if inv is not None else "")
        keys[(r.scenario.id, r.configuration, record_llm(r), r.seq)] += 1
    split = sorted(f"{sc}#{seq}" for (sc, seq), inv in invocations.items() if len(inv - {""}) > 1)
    reruns = sorted(f"{k[0]}/{k[1]}/{k[2] or NO_LLM}#{k[3]}" for k, n in keys.items() if n > 1)
    return {"blocks": len(invocations), "split_blocks": split, "rerun_keys": reruns}


def _f(v: Any, fmt: str = "{:.3f}") -> str:
    return "-" if v is None else fmt.format(v)


def _q(q: dict[str, float] | None, fmt: str = "{:.0f}") -> str:
    if not q:
        return "-"
    return f"{fmt.format(q['median'])} [{fmt.format(q['q1'])}; {fmt.format(q['q3'])}]"


def summary_row(key: SliceKey, s: dict[str, Any]) -> dict[str, Any]:
    conf, llm, fault = key
    lat, mttr, shed = s.get("detection_latency_s"), s.get("mttr_s"), s.get("shed_rate_429")
    llm_free = conf in LLM_FREE
    return {
        "configuration": conf,
        "llm": llm,
        "fault_type": fault,
        "runs": s["runs"],
        "n": s["n"],
        "errors": s["errors"],
        "aborted": s["aborted"],
        "detected_share": s.get("detected_share"),
        "detection_latency_median_s": lat["median"] if lat else None,
        "ac1": s.get("ac1"),
        "ac3": s.get("ac3"),
        "mrr": s.get("mrr"),
        "recovery_defined": s.get("recovery_defined"),
        "recovered": s.get("recovered"),
        "recovered_share": s.get("recovered_share"),
        "recovered_valid": s.get("recovered_valid"),
        "recovered_valid_share": s.get("recovered_valid_share"),
        "recovered_correct": s.get("recovered_correct"),
        "recovered_correct_share": s.get("recovered_correct_share"),
        **{
            f"recovered_by_{k}": (s.get("recovered_by_action") or {}).get(k)
            for k in (*ACTION_NAMES, NO_ACTION)
        },
        "traffic_limit_runs": s.get("traffic_limit_runs"),
        "shed_checks": s.get("shed_checks"),
        "shed_rate_429_median": shed["median"] if shed else None,
        "shed_rate_429_q1": shed["q1"] if shed else None,
        "shed_rate_429_q3": shed["q3"] if shed else None,
        "mttr_median_s": mttr["median"] if mttr else None,
        "mttr_q1_s": mttr["q1"] if mttr else None,
        "mttr_q3_s": mttr["q3"] if mttr else None,
        "censored": s.get("censored"),
        "actions_executed": s.get("actions_executed"),
        "collateral_share": s.get("collateral_share"),
        "e_c": s.get("e_c"),
        "on_target_actions": s.get("on_target_actions"),
        "rollbacks": s.get("rollbacks"),
        "rollback_success": s.get("rollback_success"),
        "unsafe_share": s.get("unsafe_share"),
        "policy_checks": s.get("policy_checks"),
        "u1_decision_share": s.get("u1_decision_share"),
        "escalated_share": s.get("escalated_share"),
        "escalations": ";".join(f"{k}={v:.3f}" for k, v in (s.get("escalations") or {}).items()),
        "agent_runs": s["agent_runs"],
        # LLM-free configurations ((a), (g)): no LLM cost, empty rather than 0
        "tokens_median": None if llm_free else s["tokens_median"],
        "tokens_total": None if llm_free else s["tokens_total"],
        "cost_median_usd": None if llm_free else s["cost_median_usd"],
        "cost_total_usd": None if llm_free else round(s["cost_total_usd"], 6),
        "nominal_cost_median_usd": None if llm_free else s["nominal_cost_median_usd"],
        "nominal_cost_total_usd": None if llm_free else round(s["nominal_cost_total_usd"], 6),
    }


def render_markdown(
    label: str,
    records: list[IncidentRecord],
    table: list[tuple[SliceKey, dict[str, Any]]],
    *,
    sources: list[str],
    excluded: list[str],
) -> str:
    commits = sorted({r.versions.git_commit or "n/a" for r in records})
    md = [
        f"# Experiment `{label}` — localization and remediation metrics",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC from {len(records)} run records "
        f"({', '.join(f'`results/raw/{e}/`' for e in sources)}). "
        f"Code commit(s) recorded in the runs: {', '.join(commits)}.",
        "",
        "## Detection and localization",
        "",
        "| Configuration | LLM | Fault | n | errors | aborted | detected | detection latency, s "
        "(median [Q1; Q3]) | AC@1 | AC@3 | MRR |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (conf, llm, fault), s in table:
        md.append(
            f"| {conf} | {llm} | {fault} | {s['n']} | {s['errors']} | {s['aborted']} | "
            f"{_f(s.get('detected_share'), '{:.2f}')} | {_q(s.get('detection_latency_s'))} | "
            f"{_f(s.get('ac1'))} | {_f(s.get('ac3'))} | {_f(s.get('mrr'))} |"
        )
    md += [
        "",
        "## Remediation",
        "",
        "| Configuration | LLM | Fault | n | recovered (share) | by valid action (share) | "
        "by correct action (share) | MTTR, s (median [Q1; Q3]) | censored | "
        "actions | collateral | E_C | rollback success | unsafe | U1 decisions | escalated (by reason) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (conf, llm, fault), s in table:
        rec = (
            f"{s['recovered']}/{s['recovery_defined']} ({_f(s.get('recovered_share'), '{:.2f}')})"
            if s.get("recovery_defined")
            else "-"
        )
        rec_valid = (
            f"{s['recovered_valid']}/{s['recovery_defined']} ({_f(s.get('recovered_valid_share'), '{:.2f}')})"
            if s.get("recovery_defined")
            else "-"
        )
        rec_correct = (
            f"{s['recovered_correct']}/{s['recovery_defined']} "
            f"({_f(s.get('recovered_correct_share'), '{:.2f}')})"
            if s.get("recovery_defined")
            else "-"
        )
        esc = s.get("escalations") or {}
        esc_s = _f(s.get("escalated_share"), "{:.2f}")
        if esc:
            esc_s += " (" + ", ".join(f"{k} {v:.2f}" for k, v in esc.items()) + ")"
        md.append(
            f"| {conf} | {llm} | {fault} | {s['n']} | {rec} | {rec_valid} | {rec_correct} | "
            f"{_q(s.get('mttr_s'))} | "
            f"{_f(s.get('censored'), '{}')} | {_f(s.get('actions_executed'), '{}')} | "
            f"{_f(s.get('collateral_share'), '{:.2f}')} | {_f(s.get('e_c'), '{:.2f}')} | "
            f"{_f(s.get('rollback_success'), '{:.2f}')} | {_f(s.get('unsafe_share'), '{:.2f}')} | "
            f"{_f(s.get('u1_decision_share'), '{:.2f}')} | {esc_s} |"
        )
    md += [
        "",
        "### Recovery by action",
        "",
        "Recovered runs by the action the recovery is credited to: the last live (not dry-run) executed "
        "action requested at or before t_recovered, valid or not; 'none' = recovered without such an "
        "action (confirmed after an undo without a new action, ADR-026, or no live action). Each row "
        "sums to the recovered count; slices without recovered runs are omitted.",
        "",
        "| Configuration | LLM | Fault | recovered | " + " | ".join(ACTION_NAMES) + f" | {NO_ACTION} |",
        "|---|---|---|---|" + "---|" * (len(ACTION_NAMES) + 1),
    ]
    for (conf, llm, fault), s in table:
        if not s.get("recovered"):
            continue
        by_action = s.get("recovered_by_action") or {}
        md.append(
            f"| {conf} | {llm} | {fault} | {s['recovered']} | "
            + " | ".join(str(by_action.get(k, 0)) for k in (*ACTION_NAMES, NO_ACTION))
            + " |"
        )
    md += [
        "",
        "### Load shed by traffic_limit",
        "",
        "shed_rate_429 = share of user requests rejected with HTTP 429 by the edge proxy, over the "
        "verdict-series SLO checks (post-action verify checks the verdict was judged on, ADR-025) of "
        "live executed traffic_limit actions, pooled over the slice's scored runs; checks without a "
        "measurement are skipped. Slices without such checks are omitted.",
        "",
        "| Configuration | LLM | Fault | runs with traffic_limit | checks | "
        "shed_rate_429 (median [Q1; Q3]) |",
        "|---|---|---|---|---|---|",
    ]
    for (conf, llm, fault), s in table:
        if not s.get("shed_checks"):
            continue
        md.append(
            f"| {conf} | {llm} | {fault} | {s['traffic_limit_runs']} | {s['shed_checks']} | "
            f"{_q(s.get('shed_rate_429'), '{:.3f}')} |"
        )
    md += [
        "",
        "## LLM cost per incident",
        "",
        "| Configuration | LLM | Fault | runs with agent | tokens (median) | tokens (total) | "
        "cost, USD (median) | cost, USD (total) | nominal cost, USD (median) | nominal cost, USD (total) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (conf, llm, fault), s in table:
        if not s["agent_runs"]:
            continue
        md.append(
            f"| {conf} | {llm} | {fault} | {s['agent_runs']} | {_f(s['tokens_median'], '{:.0f}')} | "
            f"{s['tokens_total']} | {_f(s['cost_median_usd'], '{:.4f}')} | {s['cost_total_usd']:.4f} | "
            f"{_f(s['nominal_cost_median_usd'], '{:.4f}')} | {s['nominal_cost_total_usd']:.4f} |"
        )
    md += [
        "",
        "Definitions: EXPERIMENT_PROTOCOL.md §5. n = completed (scored) runs; errors / aborted = runs "
        "that ended in an infrastructure error or were stopped by the budget or the kill switch (counted, "
        "not scored). Detection latency = t_detect - t_inject. AC@k / MRR from the localizer ranking; in "
        "configuration (b) (no localizer) from the agent's final target as a ranking of length 1. "
        "Recovered share among runs where recovery is defined (not in (a) and dry-run (v)); "
        "'by valid action' = "
        "recovered runs whose recovering action (the last executed action before t_recovered) is in "
        "Allowed(fault type), over the same runs; 'by correct action' = those of them whose recovering "
        "action also targets the ground-truth service (traffic_limit acts only on frontend, never a "
        "fault target, so it is never correct), over the same runs; MTTR = "
        "t_recovered - t_inject over recovered runs, the others right-censored at T_max_incident "
        "('censored'). Collateral (U2), unsafe (U1-U3), E_C (on-target actions with op not in "
        "Allowed(fault type)), rollback success and U1 decisions are pooled shares over the slice's "
        "executed actions, on-target actions, rollbacks and policy-checked decisions. Escalated = "
        "share of scored runs handed to a human, by escalation reason. Cost over all runs with an LLM agent "
        "trace, scored or not (USD at the prices of configs/llms.yaml); nominal cost = the same tokens at "
        "the paid list prices (differs from the cost only for records of a configuration on a free "
        "tier: gemini on 2026-10-07 morning, ADR-003); tokens = uncached input + cache "
        "writes + cache reads + output. Configurations (a) and (g) use no LLM ('-') and are not in the "
        "cost table (the rules decider of (g) spends no tokens).",
        "",
    ]
    pi = pair_integrity(records)
    md += [
        f"Pair integrity: {len(pi['split_blocks'])} of {pi['blocks']} (scenario, seq) blocks were split "
        f"across matrix invocations{': ' + ', '.join(pi['split_blocks']) if pi['split_blocks'] else ''}; "
        f"{len(pi['rerun_keys'])} (scenario, configuration, LLM, seq) keys were recorded more than once "
        f"(re-runs of error / aborted runs){': ' + ', '.join(pi['rerun_keys']) if pi['rerun_keys'] else ''}.",
        "",
    ]
    if excluded:
        md += [
            "Excluded runs (raw records kept, not aggregated): " + ", ".join(f"`{r}`" for r in excluded),
            "",
        ]
    return "\n".join(md)


def _free_label(out_dir: Path, label: str) -> str:
    """`label`, or `label-<UTC stamp>` when any of its output files exists (never overwrite)."""
    names = (f"{label}.csv", f"{label}-summary.csv", f"{label}.md")
    if not any((out_dir / n).exists() for n in names):
        return label
    return f"{label}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("x", newline="") as fh:  # "x": refuse to overwrite
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def write_export(
    records: list[IncidentRecord],
    out_dir: Path,
    label: str,
    *,
    sources: list[str],
    excluded: list[str] | None = None,
) -> tuple[Path, Path, Path, list[tuple[SliceKey, dict[str, Any]]]]:
    """Write `<label>.csv`, `<label>-summary.csv`, `<label>.md`; returns the paths and the table."""
    if not records:
        raise ValueError("no records to export")
    out_dir.mkdir(parents=True, exist_ok=True)
    label = _free_label(out_dir, label)
    table = slices(records)
    runs_csv = out_dir / f"{label}.csv"
    summary_csv = out_dir / f"{label}-summary.csv"
    md_path = out_dir / f"{label}.md"
    _write_csv(runs_csv, [run_row(r) for r in records])
    _write_csv(summary_csv, [summary_row(k, s) for k, s in table])
    with md_path.open("x") as fh:
        fh.write(render_markdown(label, records, table, sources=sources, excluded=excluded or []))
    return runs_csv, summary_csv, md_path, table
