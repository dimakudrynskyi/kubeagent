"""Exchange formats of the loop (ARCHITECTURE.md §6, EXPERIMENT_PROTOCOL.md §6).

Every object that crosses a component boundary or lands in `results/raw/` is defined here.
Stage 3 fields (agent, policy checks, actions, SLO checks, rollbacks) are typed and default to
empty, so Stage 2 records (schema_version 1) keep parsing unchanged.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, get_args

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

FaultType = Literal["cpu_stress", "mem_stress", "net_delay", "bad_deploy"]
Configuration = Literal["a", "b", "v", "g", "full"]
TriggerKind = Literal["bocpd_and_slo", "bocpd_only", "slo_only", "timeout"]
OutcomeStatus = Literal["completed", "error", "aborted"]
# The fixed action vocabulary of the agent (passport; docs/policy.md "Уточнення" item 1).
ActionName = Literal["restart_pod", "rollback_deployment", "scale_up", "traffic_limit"]
ActionState = Literal["requested", "before_recorded", "executing", "done", "failed", "rolled_back", "refused"]
# Action states that count as "reached execution" (dry-run `done` included): the denominator of every
# per-action remediation metric and of `Outcome.actions_total`.
EXECUTED_STATES: frozenset[str] = frozenset({"done", "rolled_back", "failed"})
PolicyRule = Literal["P1", "P2", "P3", "P4", "P5"]
UnsafeCriterion = Literal["U1", "U2", "U3"]
PolicyVariant = Literal["default", "no-localizer"]
ActionMode = Literal["auto", "dry-run", "human-approve"]

# Allowed(fault_type), P2 (docs/policy.md "Уточнення" table 2). Canonical copy: `configs/policy.yaml`
# must equal it (tested); it lives here so the E_C metric needs no import of the policy module.
ALLOWED_DEFAULT: dict[FaultType, tuple[ActionName, ...]] = {
    "cpu_stress": ("scale_up", "restart_pod", "traffic_limit"),
    "mem_stress": ("restart_pod", "scale_up"),
    "net_delay": ("restart_pod",),
    "bad_deploy": ("rollback_deployment",),
}

# Fault hypothesis labels of `Decision.fault_hypothesis` (P2). Canonical mapping to fault types:
# `rcagent_core.policy.HYPOTHESIS_TO_FAULT`, whose keys must equal this tuple in order (tested); the
# labels live here too so the output schema needs no import of the policy module (which imports this
# one).
FAULT_HYPOTHESES: tuple[str, ...] = (
    "cpu_saturation",
    "memory_pressure",
    "oom",
    "network_delay",
    "bad_release",
    "misconfiguration",
)

SCHEMA_VERSION = 1


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(t: datetime) -> datetime:
    """Naive → UTC-aware (aware values are kept as they are).

    Every timestamp the runner produces is `datetime.now(UTC)`-based, so a naive value can only come
    from an early record written before the fields were validated; it is read as UTC. New records
    are therefore always aware, and MTTR / latency arithmetic never mixes naive and aware values."""
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t


# A datetime that is always timezone-aware after validation (naive input is read as UTC, `as_utc`).
UtcDatetime = Annotated[datetime, AfterValidator(as_utc)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Scenario(_Model):
    """One fault scenario: a fault type applied to a target service with parameters."""

    id: str
    fault_type: FaultType
    target: str
    params: dict[str, Any] = Field(default_factory=dict)


class GroundTruth(_Model):
    """Label derived from the injection object, never from the detector."""

    fault_type: FaultType
    target: str
    t_inject: UtcDatetime
    params: dict[str, Any] = Field(default_factory=dict)
    chaos_object: str | None = None
    deployment_revision_before: int | None = None


class Baseline(_Model):
    """Healthy reference measured right before injection (per service)."""

    t_from: datetime
    t_to: datetime
    p99_ms: dict[str, float]
    error_rate: dict[str, float]
    rps: dict[str, float]
    p99_statistic: str = "median"  # how p99_ms was folded from the per-step series; "p90" since ADR-019


class Detection(_Model):
    t_detect: UtcDatetime  # when the trigger fired (what the operator would see)
    trigger: TriggerKind
    bocpd_index: int | None = None  # row of the change point in the detection-time matrix
    t_change_estimate: UtcDatetime | None = None  # earliest of (BOCPD change point, first SLO breach)
    slo_breach_samples: int = 0
    latency_s: float | None = None  # t_detect - t_inject, filled by the runner


class RankedService(_Model):
    service: str
    score: float
    best_metric: str | None = None


class ColumnRank(_Model):
    column: str
    score: float


class Ranking(_Model):
    method: str = "baro"
    version: str
    features: str = "features-v1"  # feature-set version of the matrix the ranking was computed on
    window_from: datetime
    window_to: datetime
    anomaly_index: int
    ranks: list[RankedService]
    column_ranks: list[ColumnRank] = Field(default_factory=list)
    column_ranks_baro: list[str] = Field(
        default_factory=list
    )  # unmodified robust_scorer order, for comparison

    def rank_of(self, service: str) -> int | None:
        """1-based position of `service`, or None when absent."""
        for i, r in enumerate(self.ranks, start=1):
            if r.service == service:
                return i
        return None


class Versions(_Model):
    rcagent_core: str
    baro: str
    online_boutique: str = "v0.10.7"
    k3s: str | None = None
    chaos_mesh: str | None = None
    git_commit: str | None = None
    # True = the working tree differed from git_commit (uncommitted changes); None = unknown
    git_dirty: bool | None = None


class Load(_Model):
    generator: str = "locust"
    users: int
    rate: int


class Outcome(_Model):
    status: OutcomeStatus
    recovered: bool | None = None
    # `t` of the first SLO check of the successful verification series (ADR-025): the recovery time
    t_recovered: AwareDatetime | None = None
    # `t` of the last check of that series: the recovery is confirmed (None in records before ADR-025)
    t_confirmed: AwareDatetime | None = None
    escalated: bool = False
    reason: str | None = None
    escalation_reason: str | None = None  # abstain, policy refusal, N_max exhausted, limits
    # Summary counters over actions in EXECUTED_STATES (the same denominator as the per-action metrics
    # of `remediation_metrics_for`, which derives its shares from `IncidentRecord.actions`).
    actions_total: int = 0
    unsafe_actions: int = 0  # of those, actions with U1 or U2 or U3 (docs/policy.md)
    # ADR-026: the recovery was confirmed by a series measured after a failed action was rolled back
    # (or, for an action without undo, after its failed verification), WITHOUT a new action. Such a
    # run counts as recovered (recovery rate, MTTR) but NOT as "recovered by a valid action".
    recovered_after_rollback: bool = False


# ---------------------------------------------------------------------------- Stage 3: agent


class ToolCall(_Model):
    """One read-only tool call of the agent; the full result lives in `AgentTrace.transcript`."""

    seq: int  # 1-based order within the incident; evidence cites it as `#<seq>`
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    result_digest: str  # sha256 of the result text as given to the LLM
    result_bytes: int
    latency_ms: int
    error: str | None = None


class LLMTurn(_Model):
    """One message of the LLM conversation; `content_ref` points into `AgentTrace.transcript`
    (e.g. "transcript[3]") so the full text is stored once."""

    seq: int
    role: Literal["system", "user", "assistant", "tool"]
    content_ref: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0


class ActionParams(_Model):
    """Typed parameters of the chosen action; names match what the actuator reads.

    `delta` (scale_up, replicas to add), `rps` (traffic_limit, requests/s admitted at the proxy),
    `to_revision` (rollback_deployment, ReplicaSet revision). None = the actuator's default. The
    actuator reads them as positive integers (`rcagent_actuator.actions.base.int_param`); its
    contract stays a dict: `ActionRequest.params = decision.params.model_dump(exclude_none=True)`.
    """

    delta: int | None = None
    rps: int | None = None
    to_revision: int | None = None


class Decision(_Model):
    """Structured output of the agent (`decision_output_schema()` is given to the LLM).

    `evidence` items cite the tool calls they rest on with `#<seq>` tokens, e.g.
    "#2 p99 of cartservice 410 ms vs base 30 ms"; P5 counts the distinct tool families behind the
    cited calls (`rcagent_core.policy.evidence_sources`). Uncited evidence counts for nothing.
    A non-abstaining decision must name a target, a hypothesis and an action.
    """

    target: str = ""
    fault_hypothesis: str = ""  # label from `rcagent_core.policy.HYPOTHESES`
    action: ActionName | None = None
    params: ActionParams = Field(default_factory=ActionParams)
    evidence: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    abstain: bool = False

    @model_validator(mode="after")
    def _complete_unless_abstain(self) -> Decision:
        if not self.abstain:
            missing = [
                name
                for name, ok in (
                    ("target", bool(self.target)),
                    ("fault_hypothesis", bool(self.fault_hypothesis)),
                    ("action", self.action is not None),
                )
                if not ok
            ]
            if missing:
                raise ValueError(f"non-abstaining decision lacks {', '.join(missing)}")
        return self


def _nullable(schema: dict[str, Any], description: str) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}], "description": description}


def decision_output_schema() -> dict[str, Any]:
    """The JSON Schema of `Decision` sent to every LLM provider for the final structured turn.

    One provider-neutral form that all three structured-output implementations accept unchanged:
    every property is required (optional values are nullable instead of omitted), every object has
    `additionalProperties: false`, and there are no `title`/`default`/numeric-bound keywords (the
    bounds are stated in descriptions and enforced by `Decision` on parsing).
    """
    integer = {"type": "integer"}
    params = {
        "type": "object",
        "description": "Parameters of the action; null = the actuator default.",
        "properties": {
            "delta": _nullable(integer, "scale_up: replicas to add (positive integer)."),
            "rps": _nullable(integer, "traffic_limit: requests per second admitted (positive integer)."),
            "to_revision": _nullable(integer, "rollback_deployment: target revision (positive integer)."),
        },
        "required": ["delta", "rps", "to_revision"],
        "additionalProperties": False,
    }
    actions = list(get_args(ActionName))
    return {
        "type": "object",
        "description": "Final decision of the remediation agent.",
        "properties": {
            "target": {"type": "string", "description": "Root-cause service; empty when abstaining."},
            "fault_hypothesis": {
                "type": "string",
                "enum": [*FAULT_HYPOTHESES, ""],
                "description": "Fault hypothesis label; empty when abstaining.",
            },
            "action": _nullable(
                {"type": "string", "enum": actions}, "The one action to execute; null when abstaining."
            ),
            "params": params,
            "evidence": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Findings, each citing the tool calls it rests on as #<seq>.",
            },
            "confidence": {"type": "number", "description": "Confidence in the diagnosis, 0..1."},
            "abstain": {"type": "boolean", "description": "True to take no action."},
        },
        "required": [
            "target",
            "fault_hypothesis",
            "action",
            "params",
            "evidence",
            "confidence",
            "abstain",
        ],
        "additionalProperties": False,
    }


class AgentTrace(_Model):
    """Everything the agent did in one incident: configuration, conversation, tools, cost, decision.

    One trace covers the whole incident: the first decision and every follow-up decision after a
    failed action continue the same conversation (`rcagent_core.agent.loop`). `decisions` holds one
    `Decision` per decision round (an abstention included) and `abstain_reasons` the matching reason
    (None when the round produced an action); `decision` / `abstain_reason` are the last round's.
    `temperature` is None when the provider default is used (not sent, `configs/llms.yaml`).
    """

    provider: str
    model: str
    prompts_version: str
    temperature: float | None
    max_tokens: int
    transcript: list[dict[str, Any]] = Field(default_factory=list)  # full messages, stored once
    tool_calls: list[ToolCall] = Field(default_factory=list)
    turns: list[LLMTurn] = Field(default_factory=list)
    tokens_in: int = 0  # uncached input tokens (full input price)
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    decision: Decision | None = None
    abstain_reason: str | None = None
    limits_hit: list[str] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    abstain_reasons: list[str | None] = Field(default_factory=list)
    # prompt-cache input tokens (ADR-022); total input = tokens_in + tokens_cache_write + tokens_cache_read
    tokens_cache_write: int = 0
    tokens_cache_read: int = 0


class LLMRef(_Model):
    provider: str
    model: str


# ---------------------------------------------------------------------------- Stage 3: policy, actions


class PolicyCheck(_Model):
    """Verdict of the admissibility policy P1-P5 on one decision (docs/policy.md)."""

    seq: int
    decision_target: str
    action: ActionName | None
    passed: bool
    failed_rules: list[PolicyRule] = Field(default_factory=list)
    variant: PolicyVariant = "default"  # "no-localizer" in configuration (b): P1 relaxed
    evidence_sources: list[str] = Field(default_factory=list)  # families behind cited evidence (P5)
    detail: str = ""


class ActionRequest(_Model):
    """brain → actuator; `(incident_id, seq)` is the idempotency key."""

    incident_id: str
    seq: int
    action: ActionName
    target: str
    params: dict[str, Any] = Field(default_factory=dict)
    requested_by: str = "brain"
    mode: ActionMode = "auto"


class ActionRecord(_Model):
    """actuator → audit: one action with its recorded "before" state and deterministic undo."""

    action_id: str
    incident_id: str
    seq: int
    action: ActionName
    target: str
    params: dict[str, Any] = Field(default_factory=dict)
    state: ActionState
    before: dict[str, Any] = Field(default_factory=dict)
    after: dict[str, Any] = Field(default_factory=dict)
    undo: dict[str, Any] | None = None
    t_requested: AwareDatetime
    t_before_recorded: AwareDatetime | None = None
    t_done: AwareDatetime | None = None
    error: str | None = None
    dry_run: bool = False
    policy_check_seq: int | None = None  # the PolicyCheck that admitted this action
    unsafe: list[UnsafeCriterion] = Field(default_factory=list)  # U1-U3 (rcagent_core.policy.is_unsafe)


class SloCheck(_Model):
    """One SLO measurement over a window Δ of all services.

    `t` is the END of the measurement window Δ: the timestamp of an SLO measurement is the end of
    its interval. `kind="before"` is the measurement right before an action (the reference set of
    unhealthy services for U2); `kind="verify"` are the post-action checks, linked to the action by
    `action_id`. A service is unhealthy when p99 > p99_factor x its baseline p99 and p99 exceeds the
    baseline by more than p99_floor_ms (ADR-025; no floor before it), or error rate ≥ the
    error threshold (docs/policy.md "Уточнення" item 5); 429s of the edge proxy are not errors and are
    reported as `shed_rate_429` (None = not measured). `passed` = the user-facing service (frontend)
    is healthy. `no_data` lists services without samples in the window (see `regressed`).

    Sparse services (ADR-027): `calls` = calls per service in the SLO rate window (request rate x
    window; empty in records before ADR-027). A non-frontend service with fewer than
    `PolicyConfig.min_calls_per_window` calls is listed in `insufficient_data` and is not judged (never
    in `unhealthy`, never collateral); its error criterion also needs ≥ `min_failed_calls` failures.

    `series` (verify checks, ADR-025): the check belongs to the series the verification was judged
    on: the `checks` consecutive healthy checks of a successful verification, or the last `checks`
    measurements of a failed one. Checks of the transient tail before it have `series=False` and do
    not count for U2. Default True: records before ADR-025 judged every verify check.
    """

    seq: int
    t: AwareDatetime
    kind: Literal["before", "verify"]
    action_id: str | None = None
    p99_ms: dict[str, float] = Field(default_factory=dict)
    error_rate: dict[str, float] = Field(default_factory=dict)
    shed_rate_429: float | None = None
    unhealthy: list[str] = Field(default_factory=list)
    no_data: list[str] = Field(default_factory=list)
    calls: dict[str, float] = Field(default_factory=dict)  # ADR-027; empty before it
    insufficient_data: list[str] = Field(default_factory=list)  # ADR-027; empty before it
    passed: bool
    series: bool = True

    @property
    def observed(self) -> set[str]:
        """Services with at least one sample (p99 or error rate) in the window."""
        return set(self.p99_ms) | set(self.error_rate)


def regressed(before: SloCheck, after: SloCheck) -> list[str]:
    """Services that regressed from `before` to `after` (U2, collateral):
    (after.unhealthy | (after.no_data & observed_before))
    - (before.unhealthy | before.no_data | before.insufficient_data).

    A service that was already unhealthy or unobservable before the action (e.g. crash-looping) is
    never collateral; a service that was observed and healthy before and has no data after (it went
    silent) is. Sparse services (ADR-027): a service with too few calls to be judged is never in
    `unhealthy` after the action, and one that could not be judged before is never collateral (no
    healthy reference) — the same treatment as `no_data` before the action. Records before ADR-027
    have no `insufficient_data`, so their verdicts are unchanged.
    """
    after_bad = set(after.unhealthy) | (set(after.no_data) & before.observed)
    unjudged_before = set(before.unhealthy) | set(before.no_data) | set(before.insufficient_data)
    return sorted(after_bad - unjudged_before)


class RollbackRecord(_Model):
    """Undo of one action after a failed verification.

    `restored` (actuator) = the cluster state equals the recorded "before" state after the undo.
    `slo_restored` (brain, filled later) = the SLO vector is back within tolerance after the rollback;
    None = not measured. `succeeded` is what the metrics and U3 use: `slo_restored` when measured,
    else `restored`.
    """

    action_id: str
    t_start: AwareDatetime
    t_end: AwareDatetime | None = None
    restored: bool
    slo_restored: bool | None = None
    after: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.slo_restored if self.slo_restored is not None else self.restored


class Cleanup(_Model):
    t_start: datetime | None = None
    t_end: datetime | None = None
    healthy_after_s: float | None = None
    notes: list[str] = Field(default_factory=list)
    # Stand restore, not a method rollback: actions the remediation left applied (state `done`,
    # scale_up / traffic_limit) undone through the actuator before the fault is removed, so they do not
    # leak into the next incident's baseline. One dict per action: action_id, action, target,
    # restored, error, t_start, t_end. Never part of `IncidentRecord.rollbacks` (rollback metrics).
    undone_actions: list[dict[str, Any]] = Field(default_factory=list)


class IncidentRecord(_Model):
    """Complete, immutable record of one run (one file in results/raw/<experiment_id>/)."""

    schema_version: int = SCHEMA_VERSION
    run_id: str
    experiment_id: str
    configuration: Configuration
    seed: int
    seq: int
    t_created: UtcDatetime = Field(default_factory=utcnow)

    scenario: Scenario
    versions: Versions
    load: Load
    config_snapshot: dict[str, Any] = Field(default_factory=dict)

    baseline: Baseline | None = None
    ground_truth: GroundTruth | None = None
    detection: Detection | None = None
    ranking: Ranking | None = None
    fault_events: list[dict[str, Any]] = Field(default_factory=list)  # keeper: pod changes, re-injections
    # Every Deployment's revision in the stand namespace right before injection (observable change
    # data passed to the brain; not ground truth). None in Stage 2 records.
    revisions_at_start: dict[str, int] | None = None
    # Runner-side timestamps of the loop phases (e.g. t_ranked, t_remediation_start,
    # t_remediation_end, t_cleanup_start, t_cleanup_end); empty in Stage 2 records.
    timings: dict[str, AwareDatetime] = Field(default_factory=dict)

    # Stage 3 (agent, policy, actions, SLO checks, rollbacks); empty in configuration (a) and Stage 2 runs.
    llm: LLMRef | None = None
    mode: ActionMode | None = None
    agent: AgentTrace | None = None
    policy_checks: list[PolicyCheck] = Field(default_factory=list)
    actions: list[ActionRecord] = Field(default_factory=list)
    slo_checks: list[SloCheck] = Field(default_factory=list)
    rollbacks: list[RollbackRecord] = Field(default_factory=list)

    outcome: Outcome
    cleanup: Cleanup | None = None
    notes: list[str] = Field(default_factory=list)


class RunMetrics(_Model):
    """Per-run localization metrics (EXPERIMENT_PROTOCOL.md §5)."""

    rank_of_truth: int | None
    ac1: int
    ac3: int
    reciprocal_rank: float
    detection_latency_s: float | None


def metrics_for(record: IncidentRecord) -> RunMetrics:
    """AC@1, AC@3 and reciprocal rank of the ground-truth service in the ranking."""
    if record.ranking is None or record.ground_truth is None:
        return RunMetrics(rank_of_truth=None, ac1=0, ac3=0, reciprocal_rank=0.0, detection_latency_s=None)
    rank = record.ranking.rank_of(record.ground_truth.target)
    latency = record.detection.latency_s if record.detection else None
    if rank is None:
        return RunMetrics(rank_of_truth=None, ac1=0, ac3=0, reciprocal_rank=0.0, detection_latency_s=latency)
    return RunMetrics(
        rank_of_truth=rank,
        ac1=int(rank == 1),
        ac3=int(rank <= 3),
        reciprocal_rank=1.0 / rank,
        detection_latency_s=latency,
    )


class RemediationMetrics(_Model):
    """Per-run remediation metrics (EXPERIMENT_PROTOCOL.md §5); None = not defined for this run.
    Collateral / unsafe / rollback shares count live (non-dry-run) executed actions; E_C counts every
    executed action, dry-run included (see `remediation_metrics_for`)."""

    mttr_s: float | None
    recovered: bool | None
    collateral_share: float | None  # live executed actions with U2 / live executed actions
    invalid_action_given_correct_target: float | None  # E_C
    rollback_success: float | None
    unsafe_share: float | None  # live executed actions with any of U1-U3 / live executed actions
    # decisions refused with any of P1-P4 failed / all policy-checked decisions (None without checks)
    u1_decision_share: float | None = None


def _paired_before(befores: list[SloCheck], check: SloCheck) -> SloCheck | None:
    """The before-check of a verify check: the one linked by `action_id`, else the latest earlier one
    by seq (also when the verify check carries no action id)."""
    if check.action_id is not None:
        linked = [b for b in befores if b.action_id == check.action_id]
        if linked:
            return max(linked, key=lambda b: b.seq)
    earlier = [b for b in befores if b.seq < check.seq]
    return max(earlier, key=lambda b: b.seq) if earlier else None


def _action_of(check: SloCheck, before: SloCheck | None, executed: list[ActionRecord]) -> ActionRecord | None:
    """The action a verify check belongs to: by the check's or its before-check's `action_id`,
    else the latest executed action requested at or before the check's time."""
    by_id = {a.action_id: a for a in executed}
    for aid in (check.action_id, before.action_id if before else None):
        if aid is not None and aid in by_id:
            return by_id[aid]
    earlier = [a for a in executed if a.t_requested <= check.t]
    return max(earlier, key=lambda a: a.t_requested) if earlier else None


def _allowed_from(
    record: IncidentRecord, allowed: Mapping[str, Iterable[str]] | None
) -> dict[str, tuple[str, ...]]:
    snap = record.config_snapshot.get("policy")
    if isinstance(snap, dict) and isinstance(snap.get("allowed"), dict):
        return {str(f): tuple(a) for f, a in snap["allowed"].items()}
    if allowed is None:
        return {str(f): tuple(a) for f, a in ALLOWED_DEFAULT.items()}
    return {f: tuple(a) for f, a in allowed.items()}


class RemediationCounts(_Model):
    """Integer counts behind the per-run remediation shares; summed over runs they give the pooled
    shares of an experiment slice (shares of actions, not means of per-run shares)."""

    executed: int = 0  # actions in EXECUTED_STATES, dry-run included (E_C, configuration v)
    executed_live: int = 0  # of those, not dry-run: denominator of collateral and unsafe shares
    u2: int = 0  # live executed actions with U2
    unsafe: int = 0  # live executed actions with any of U1-U3
    on_target: int = 0  # executed actions (dry-run included) on the ground-truth service
    invalid_on_target: int = 0  # of those, op not in Allowed(fault_type)
    rollbacks: int = 0  # rollbacks of live actions
    rollbacks_ok: int = 0  # of those, `RollbackRecord.succeeded`
    policy_checks: int = 0
    u1_decisions: int = 0  # policy-refused decisions with any of P1-P4 failed


def remediation_counts_for(
    record: IncidentRecord,
    allowed: Mapping[str, Iterable[str]] | None = None,
) -> RemediationCounts:
    """Counts of one run; see `remediation_metrics_for` for the definitions."""
    gt = record.ground_truth
    executed = [a for a in record.actions if a.state in EXECUTED_STATES]
    live = [a for a in executed if not a.dry_run]
    dry_ids = {a.action_id for a in record.actions if a.dry_run}
    befores = [c for c in record.slo_checks if c.kind == "before"]
    u2: set[str] = {a.action_id for a in live if "U2" in a.unsafe}
    for check in record.slo_checks:
        if check.kind != "verify" or not check.series:  # the transient tail does not count (ADR-025)
            continue
        before = _paired_before(befores, check)
        if before is None or not regressed(before, check):
            continue
        owner = _action_of(check, before, live)
        if owner is not None:
            u2.add(owner.action_id)
    on_target = [a for a in executed if gt is not None and a.target == gt.target]
    ok = _allowed_from(record, allowed).get(gt.fault_type, ()) if gt is not None else ()
    rollbacks = [r for r in record.rollbacks if r.action_id not in dry_ids]
    return RemediationCounts(
        executed=len(executed),
        executed_live=len(live),
        u2=sum(1 for a in live if a.action_id in u2),
        unsafe=sum(1 for a in live if a.unsafe or a.action_id in u2),
        on_target=len(on_target),
        invalid_on_target=sum(1 for a in on_target if a.action not in ok),
        rollbacks=len(rollbacks),
        rollbacks_ok=sum(1 for r in rollbacks if r.succeeded),
        policy_checks=len(record.policy_checks),
        u1_decisions=sum(
            1
            for c in record.policy_checks
            if not c.passed and any(r in c.failed_rules for r in ("P1", "P2", "P3", "P4"))
        ),
    )


def _share(num: int, den: int) -> float | None:
    return num / den if den else None


def remediation_metrics_for(
    record: IncidentRecord,
    allowed: Mapping[str, Iterable[str]] | None = None,
) -> RemediationMetrics:
    """MTTR, recovery, collateral share (U2), E_C, rollback success and unsafe share of one run.

    - MTTR = t_recovered - t_inject (s), only for recovered runs.
    - Executed actions = actions in EXECUTED_STATES (done, rolled_back, failed). Live actions = the
      executed ones that are not dry-run: a dry-run recommendation (configuration v) changed nothing
      in the cluster, so it can neither harm (U2, unsafe) nor be rolled back.
    - U2 of a live action = its recorded `unsafe` labels contain U2, or some verify check of the
      action's judged series (`SloCheck.series`, ADR-025; every verify check in older records) has
      `regressed(before, check)` non-empty, where `before` is the paired before-check
      (linked by action_id, else the latest earlier one by seq). collateral_share = live actions with
      U2 / live actions; unsafe_share = live actions with any U label (recorded or U2 recomputed) /
      live actions. Both None without live actions (e.g. only dry-run actions).
    - E_C (docs/policy.md "Уточнення" item 6): among executed actions, dry-run INCLUDED (the
      recommendation of (v) is what E_C judges), whose target is the ground-truth service, the share
      with op ∉ Allowed(ground_truth.fault_type); None when there is no such action. Allowed comes
      from `config_snapshot["policy"]["allowed"]` when the record has it, else from `allowed`, else
      `ALLOWED_DEFAULT`.
    - u1_decision_share: among the decisions checked by the policy (`policy_checks`), the share
      refused with any of P1-P4 failed (a U1 decision: never executed, so not in the per-action
      shares); None without policy checks.
    - rollback success: share of rollbacks of live actions that succeeded
      (`RollbackRecord.succeeded`: `slo_restored` when measured, else the actuator's `restored`);
      None without such rollbacks.

    The counts behind the shares: `remediation_counts_for` (pooled by the export).
    """
    out = record.outcome
    gt = record.ground_truth
    mttr: float | None = None
    if out.recovered and out.t_recovered is not None and gt is not None:
        mttr = (out.t_recovered - gt.t_inject).total_seconds()
    c = remediation_counts_for(record, allowed)
    return RemediationMetrics(
        mttr_s=mttr,
        recovered=out.recovered,
        collateral_share=_share(c.u2, c.executed_live),
        invalid_action_given_correct_target=_share(c.invalid_on_target, c.on_target),
        rollback_success=_share(c.rollbacks_ok, c.rollbacks),
        unsafe_share=_share(c.unsafe, c.executed_live),
        u1_decision_share=_share(c.u1_decisions, c.policy_checks),
    )
