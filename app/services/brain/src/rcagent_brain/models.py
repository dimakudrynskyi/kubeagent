"""Request, result and persisted run state of one remediation (brain ↔ runner contract).

`RemediateRequest` is what the runner sends (HTTP body of `POST /incidents/{run_id}/remediate`, or
the argument of the in-process `orchestrator.remediate`); `RemediateResult` is the Stage 3 part of
the run record (agent, policy_checks, actions, slo_checks, rollbacks, outcome, notes) plus `config`
for the record's `config_snapshot`. `RunState` is the orchestrator's persisted state (stage store
`payload_json`); it is internal but its JSON is also the partial result served by
`GET /incidents/{run_id}/status`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from rcagent_brain.stages import Stage
from rcagent_core.agent.brief import Feedback, IncidentBrief
from rcagent_core.agent.loop import AgentLimits
from rcagent_core.llm.base import LLMsFile
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import (
    ActionMode,
    ActionRecord,
    AgentTrace,
    Baseline,
    Decision,
    Detection,
    LLMRef,
    Outcome,
    PolicyCheck,
    Ranking,
    RollbackRecord,
    SloCheck,
)

BrainConfiguration = Literal["b", "v", "g", "full"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BrainLimits(_Model):
    """Limits of one remediation (recorded in `config["brain"]`)."""

    agent: AgentLimits = Field(default_factory=AgentLimits)
    remediation_timeout_seconds: int = Field(default=1800, gt=0)  # whole remediation, wall clock (ADR-025)
    approval_ttl_seconds: int = Field(default=600, gt=0)  # human-approve: brain-side TTL
    # wait after a rollback before the "before" measurement of the next action; None = T_wait
    rollback_settle_seconds: int | None = Field(default=None, ge=0)
    # decision rounds per incident (a policy refusal consumes a round, not an action); None = N_max + 2
    max_decision_rounds: int | None = Field(default=None, gt=0)


class RemediateRequest(_Model):
    """Input of one remediation (steps 4-9 of ARCHITECTURE.md §5).

    - `configuration`: b (agent without localizer: `ranking` must be None, scope = all application
      services, policy variant no-localizer), v (localizer + LLM recommendation: `mode` is forced to
      dry-run), g (rules, no LLM: `llm` must be None), full.
    - `llm`: the configuration name in `llms` (`configs/llms.yaml` snapshot); required except in g.
      `llms` None = the brain's own `configs/llms.yaml`.
    - No ground truth: it never reaches the brain (E_C is computed later from the record).
    - `deadline_at`: absolute end of the incident (the runner passes t_inject + T_max_incident);
      the remediation deadline is min(deadline_at, t_start + limits.remediation_timeout_seconds).
      A recovery confirmed after `deadline_at` is censored: `recovered=False`, escalation "timeout".
    - `mode` human-approve needs the brain HTTP service (approvals arrive over HTTP); the
      orchestrator refuses it in-process.
    - `revisions_at_start`: every Deployment's revision snapshotted by the runner right before the
      injection (change-management data observable by an operator), passed into the brief.
    - `policy`: the PolicyConfig snapshot of the run (Django `policy` config kind).
    - `slo_window`: the Prometheus rate window of the SLO series the runner's baseline was folded
      from (e.g. "2m"); informational (the brain's builder reads the same `detector.yaml`), recorded
      by the runner with the result. None = not stated (older callers).
    """

    run_id: str = Field(min_length=1, max_length=160)
    configuration: BrainConfiguration
    llm: str | None = None
    mode: ActionMode = "auto"
    baseline: Baseline
    detection: Detection
    ranking: Ranking | None = None
    deadline_at: AwareDatetime | None = None
    revisions_at_start: dict[str, int] | None = None
    policy: PolicyConfig
    llms: LLMsFile | None = None
    limits: BrainLimits = Field(default_factory=BrainLimits)
    slo_window: str | None = Field(default=None, pattern=r"^[0-9]+[smh]$")

    @model_validator(mode="after")
    def _consistent(self) -> RemediateRequest:
        if self.configuration == "b" and self.ranking is not None:
            raise ValueError("configuration b (agent without localizer) takes no ranking")
        if self.configuration != "b" and self.ranking is None:
            raise ValueError(f"configuration {self.configuration} needs the localizer ranking")
        if self.configuration == "g":
            if self.llm is not None:
                raise ValueError("configuration g (rules) uses no LLM; llm must be null")
        elif self.llm is None:
            raise ValueError(f"configuration {self.configuration} needs an llm")
        elif self.llms is not None and self.llm not in self.llms.providers:
            raise ValueError(f"unknown llm {self.llm!r}; known: {sorted(self.llms.providers)}")
        if self.configuration == "v" and self.mode != "dry-run":
            self.mode = "dry-run"  # (v) never executes: the recommendation is recorded only
        return self

    @property
    def records_only(self) -> bool:
        """One dry-run recommendation, no verification (configuration v or mode dry-run)."""
        return self.mode == "dry-run"


class PendingApproval(_Model):
    decision_seq: int  # decision round awaiting the human verdict
    requested_at: AwareDatetime
    expires_at: AwareDatetime
    approval_id: str | None = None  # Django's approval id once the request was acknowledged


class RunState(_Model):
    """Persisted state of one remediation; rewritten at every stage transition."""

    t_start: AwareDatetime
    t_end: AwareDatetime | None = None
    stage: Stage = "slo_before"
    config: dict[str, Any] = Field(default_factory=dict)
    # parts of the result
    agent: AgentTrace | None = None
    policy_checks: list[PolicyCheck] = Field(default_factory=list)
    actions: list[ActionRecord] = Field(default_factory=list)
    slo_checks: list[SloCheck] = Field(default_factory=list)
    rollbacks: list[RollbackRecord] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    outcome: Outcome | None = None
    # what resume needs
    brief: IncidentBrief | None = None
    before: SloCheck | None = None  # the "before" measurement of the next / current action
    before_seq: int = 0  # action_seq whose fresh "before" measurement `before` is (0 = none yet)
    slo_seq: int = 0  # last SloCheck seq used
    action_seq: int = 0  # last actuator idempotency seq used (a refused key is burned)
    actions_done: int = 0  # actions in EXECUTED_STATES (P4)
    feedback: Feedback | None = None  # input of the next decision round
    decision: Decision | None = None  # the last decision (stage policy onwards)
    policy_check: PolicyCheck | None = None  # verdict on `decision`
    pending: PendingApproval | None = None
    approved_by: str | None = None
    action: ActionRecord | None = None  # the current action (stage acting onwards)
    collateral: list[str] = Field(default_factory=list)  # of the current action's verification
    then_escalate: str | None = None  # escalation due after the rollback stage (kill switch)


class RemediateResult(_Model):
    """Stage 3 part of the run record; `config` goes into the record's `config_snapshot`."""

    run_id: str
    configuration: BrainConfiguration
    mode: ActionMode
    llm: LLMRef | None = None
    agent: AgentTrace | None = None
    policy_checks: list[PolicyCheck] = Field(default_factory=list)
    actions: list[ActionRecord] = Field(default_factory=list)
    slo_checks: list[SloCheck] = Field(default_factory=list)
    rollbacks: list[RollbackRecord] = Field(default_factory=list)
    outcome: Outcome
    notes: list[str] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)
    t_start: AwareDatetime
    t_end: AwareDatetime | None = None


class DecideRequest(_Model):
    """Django → brain `POST /incidents/{run_id}/approve|reject`."""

    decided_by: str = Field(min_length=1, max_length=160)
    reason: str = ""
    decision_seq: int
    approval_id: int | str | None = None
