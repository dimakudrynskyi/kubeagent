"""Localization of a run as scored in the thesis (EXPERIMENT_PROTOCOL.md section 5).

Configuration (b) has no localizer: its "ranking" is the agent's final target as a ranking of length
one. This mirrors `rcagent_runner.export.agent_final_target` / `localization_for` (the web image does
not depend on the runner package, and `rcagent_core` has no shared helper), so the control plane and
the exported tables agree: ground truth named by the agent -> rank 1 (AC@1 = AC@3 = 1), otherwise the
truth is absent from the ranking (rank None, counts 0). Keep the two in sync.
"""

from __future__ import annotations

from rcagent_core.schemas import IncidentRecord, RankedService, Ranking, RunMetrics, metrics_for


def agent_final_target(record: IncidentRecord) -> str | None:
    """Target of the agent's last decision that named one and did not abstain."""
    if record.agent is None:
        return None
    decisions = list(record.agent.decisions) or ([record.agent.decision] if record.agent.decision else [])
    for d in reversed(decisions):
        if d is not None and d.target and not d.abstain:
            return d.target
    return None


def localization_record(record: IncidentRecord) -> IncidentRecord:
    """The record as the localization metrics see it: in (b) the ranking is the agent's final target."""
    if record.configuration != "b":
        return record
    target = agent_final_target(record)
    if target is None:
        return record.model_copy(update={"ranking": None})
    t = record.ground_truth.t_inject if record.ground_truth else record.t_created
    ranking = Ranking(
        method="agent_target",
        version="agent-final-target",
        window_from=t,
        window_to=t,
        anomaly_index=0,
        ranks=[RankedService(service=target, score=1.0)],
    )
    return record.model_copy(update={"ranking": ranking})


def localization_metrics(record: IncidentRecord) -> RunMetrics:
    """AC@1, AC@3, reciprocal rank and rank of the truth under the rule above."""
    return metrics_for(localization_record(record))
