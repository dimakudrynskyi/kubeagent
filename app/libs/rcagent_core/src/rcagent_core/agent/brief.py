"""Inputs of a decision round: the incident brief (first round) and the feedback (later rounds).

Both are built by the orchestrator from the run record and rendered into the agent's conversation
by `rcagent_core.agent.prompts` (`verify_v1`, `feedback_v1`). The rule-based configuration (g)
reads the same objects, so every configuration sees the same incident context.

`DecisionSession` is the interface shared by the LLM agent (`loop.AgentSession`) and the rules
(`rules.RulesSession`): `start(brief)` runs the first round, `follow_up(feedback)` the next one, and
`trace` accumulates everything into one `AgentTrace`.
"""

from __future__ import annotations

from typing import Any, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from rcagent_core.schemas import (
    ActionName,
    ActionState,
    AgentTrace,
    Decision,
    PolicyCheck,
    RankedService,
    RollbackRecord,
    SloCheck,
    TriggerKind,
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IncidentBrief(_Model):
    """What the agent is told about the incident before investigating.

    - `incident_id`: the run id of the record; also the key of the per-incident budget.
    - `top_k`: the localizer's candidates (the first `PolicyConfig.k` are shown), or None in
      configuration (b) "agent without localizer": no ranking, every application service is a
      candidate and `scope` lists them all.
    - `scope`: the services the tools accept (S(R) = top-k + 1-hop neighbours, or all services in
      (b)); must equal the tool box scope.
    - `neighbours`: 1-hop dependency neighbours of each candidate (empty in (b)).
    - `baseline_p99_ms`: per-service baseline p99 (ms) of the run, for the SLO lines of the brief.
    - `window_from`: start of the ranking window (t_detect - 10 min), shown in the brief.
    - `revisions_at_start`: every Deployment's revision as snapshotted by the runner right before
      the injection (observable change-management data of the stand, not the ground truth: it
      lists all services, not the target). The rules of configuration (g) detect a rollout as
      `revision != revisions_at_start[service]`; None = no snapshot (fallback in `rules.py`).
    - `actions_done`: actions already taken in this incident. N_max comes from `PolicyConfig.n_max`
      only (single source).
    """

    incident_id: str
    t_detect: AwareDatetime
    trigger: TriggerKind
    slo_before: SloCheck
    baseline_p99_ms: dict[str, float] = Field(default_factory=dict)
    top_k: list[RankedService] | None
    scope: list[str]
    neighbours: dict[str, list[str]] = Field(default_factory=dict)
    window_from: AwareDatetime
    revisions_at_start: dict[str, int] | None = None
    actions_done: int = 0
    # Deprecated and ignored: N_max is rendered from `PolicyConfig.n_max` only. Kept so callers
    # written against the first version still validate; to be removed once they drop it.
    n_max: int | None = None


class Feedback(_Model):
    """Outcome of the previous decision, given to the agent before the next decision round.

    Either the action was executed and the SLO verification failed (`verify_checks`, `rollback`),
    or the policy refused the decision before execution (`policy_check` with failed rules;
    `state="refused"`, no checks). `action` is None when the decision had no action.
    """

    action: ActionName | None = None
    target: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    state: ActionState | None = None
    slo_before: SloCheck | None = None
    verify_checks: list[SloCheck] = Field(default_factory=list)
    rollback: RollbackRecord | None = None
    policy_check: PolicyCheck | None = None
    actions_remaining: int
    # ADR-026 (rendered from prompts-v3 on): the latest SLO measurement before the next decision
    # (after the rollback and its settle wait, or the last check of the re-check series), and the
    # re-check series measured without a new action when the post-rollback measurement was healthy
    # but no confirmed series followed (empty when no re-check ran).
    slo_latest: SloCheck | None = None
    recheck: list[SloCheck] = Field(default_factory=list)


class DecisionSession(Protocol):
    """One incident's decision process (LLM agent or rules); see the module docstring."""

    @property
    def trace(self) -> AgentTrace: ...

    @property
    def decision(self) -> Decision | None: ...

    def follow_up(self, feedback: Feedback) -> Decision: ...
