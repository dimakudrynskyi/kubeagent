"""The remediation orchestrator: steps 4-9 of the loop (docs/ARCHITECTURE.md §5).

    slo_before ─▶ deciding ─▶ policy ─┬─ refused ─▶ (feedback) deciding … or escalate "policy"
                    ▲                 ├─ human-approve ─▶ awaiting_approval ─┬─ approved ─▶ acting
                    │                 │                                      ├─ rejected ─▶ escalate
                    │                 │                                      └─ TTL ──────▶ escalate
                    │                 └─ auto / dry-run ─▶ acting
                    │                                        ├─ dry-run (any) ─▶ done (recovered None)
                    │                                        ├─ refused ─────▶ escalate (kill switch)
                    │                                        ├─ failed ──────▶ rollback (g: escalate)
                    │                                        └─ done ────────▶ verifying
                    │                                                   ├─ passed ─▶ done (recovered)
                    │                                                   └─ failed ─▶ rollback (g: escalate)
                    └──── feedback (actions_done < N_max) ◀── rollback ─▶ new "before" measurement
                                   ▲                                        └─ healthy ─▶ re-check (no action)
                                   └──────────────────────── not confirmed ◀────────────────┤
                                                       done (recovered_after_rollback) ◀─ confirmed

Usable in-process (`remediate(req, deps, store=...)`: the runner calls it directly on the k3s server,
with its own stage store, owner "inprocess:<pid>") and wrapped by the HTTP app (`rcagent_brain.app`,
owner "http"). Each owner kind resumes only its own runs. Mode human-approve needs the HTTP app.

Configurations (`RemediateRequest.configuration`):

- full: everything above; modes auto, human-approve, dry-run.
- b (agent without localizer): no ranking; the brief has `top_k=None` and the scope of every
  application service; the policy runs its no-localizer variant (`PolicyContext.top_k=None`).
- v (localizer + LLM recommendation): mode forced to dry-run. The admitted decision goes to the
  actuator in dry-run (recorded with its "before" state, nothing written); one decision only, no
  verification: `outcome.recovered = None`. Whatever executed state the actuator answers (`done`, or
  `failed` when `validate` rejects the action) ends the run. Mode dry-run in b / full behaves the same
  way.
- g (rules, no LLM): `RulesAgent` decides; the action is executed and the SLO checks still run, as a
  MEASUREMENT (recovered / t_recovered / t_confirmed are recorded for MTTR), but there is no rollback and no
  follow-up decision: one decision, one action (ARCHITECTURE.md §5 "without SLO verification
  and rollback" is read as "the result does not drive a rollback").

Decision rounds and accounting. One round = one `Decision` of the session (`trace.decisions`).
An action counts toward N_max (P4, `actions_done`) when it reached an EXECUTED_STATE (done, failed,
rolled_back). A policy refusal consumes a round but not an action; after a refusal (b / full) the
agent gets the refusal as feedback and is asked again while `actions_done < N_max` and the number of
rounds is below `max_decision_rounds` (default N_max + 2, so N_max actions plus two refusals at most;
the cap prevents a refuse/ask loop), else escalation "policy". A refused decision with P1-P4 failed
is a U1 decision; it executes nothing, so it is not in `Outcome.unsafe_actions` (which counts executed
actions), and it is listed in `notes` (the record keeps the PolicyCheck with its failed rules).

Fresh "before". Right before each executed action (not in dry-run) the SLO is measured once more
(kind "before", `RunState.before_seq` = the action seq it belongs to, persisted): it is the reference
set of unhealthy services for U2 of that action. The brief's measurement (taken before the decision,
possibly minutes earlier) stays what the agent saw.

U2 is measured only for actions that were verified: a `failed` action (or one whose verification the
deadline prevented) has no verify checks, so no U2 measurement.

Verification (`SloChecker.verify`, ADR-025) is series-based: after T_wait the SLO is measured every
interval until `checks` consecutive good measurements (passed, no regression vs the fresh "before")
or until `verify_window_seconds` after T_wait is exhausted (failure). The number of verify checks is
therefore variable (M .. window // interval + 1). On success `Outcome.t_recovered` = the first check
of the series, `Outcome.t_confirmed` = the last, and a note records both. The collateral (U2) is
judged on the series only (`SloCheck.series`), not on the transient tail before it.

Verification failure (b / full). The action is rolled back through the actuator if it has an undo
(restart_pod has none), the brain waits `rollback_settle_seconds` (default
T_wait) and measures the SLO once: that measurement is the "before" check of the NEXT action
(kind "before"). `RollbackRecord.slo_restored` = `not regressed(before_of_the_action, that
measurement)`: no service is unhealthy (or went silent) that was healthy and observed right before
the rolled-back action — the SLO meaning of "the rollback restored the state before the action"
(policy.md U3). Services already unhealthy before the action (the fault itself) do not count. The
action's `unsafe` labels = `is_unsafe(policy_check, verify.collateral, rollback)`. Then, if
`actions_done < N_max` (and rounds remain), the agent gets `Feedback` (state, verify checks, rollback)
and decides again; else escalation "n_max". A rollback that does not restore the state ends the
run with escalation "rollback_failed" and no further actions, in one of two ways:

- the actuator answers 2xx with `RollbackRecord(restored=False)` (the undo ran, the cluster is not
  back in the recorded "before" state): a result of the method. The record goes to `rollbacks` as
  returned; there is no settle wait and no SLO measurement, so `slo_restored` stays None and
  `RollbackRecord.succeeded` = `restored` = False; the action's `unsafe` labels get U3; status
  completed (scored). A pending kill-switch escalation (a failed action under the kill switch) keeps
  precedence: "kill_switch", aborted. It also takes precedence over the deadline ("timeout");
- the actuator call raises (`ActuatorUnavailable`: unreachable or 5xx after the retries;
  `RollbackRefused`: 409 although the action has an undo; any other non-2xx): the brain records
  `RollbackRecord(restored=False, error="<code>: ...")` (U3 on the action as well), status error (an
  infrastructure failure, not scored; `recovered=None`).

Re-check after a rollback (ADR-026). When that post-rollback measurement is healthy (`passed` and no
regression vs the failed action's "before"; also after a failed action without undo, where it is
taken right after the verification), the same series verification (`SloChecker.verify`) runs
WITHOUT a new action, with T_wait = 0 (the settle wait already happened; the first check is taken
right away, then every interval within `verify_window_seconds`). Its checks are kind "before" without
`action_id` (no action is verified; they are not attributed to the rolled-back action, so they do not
count for its U2). A confirmed series ends the run: `recovered=True`, t_recovered / t_confirmed of
that series, `Outcome.recovered_after_rollback=True` and a note; the export counts such a run as
recovered but not as recovered by a valid action. A series cut by the deadline escalates "timeout".
Otherwise the run continues as above (the last check becomes the "before" reference, the feedback
carries the series in `Feedback.recheck` and the latest measurement in `Feedback.slo_latest`).

Escalation reasons (`Outcome.escalation_reason`) and `Outcome.status`:

- completed (a result of the method): `abstain: <reason>` (the model or the rules abstained, or no
  valid structured decision), `policy`, `n_max`, `max_rounds`, `rejected`, `approval_timeout`,
  `action_failed` (g), `not_recovered` (g), `timeout`, `rollback_failed` when the actuator answered
  2xx with `restored=False`, `budget` when the PER-INCIDENT API cap
  stopped the agent (agent abstain reason "budget (incident cap): ..."; a limit of the method, the
  matrix continues; ADR-022);
- aborted (not a result; `recovered=None`): `kill_switch`, `budget` when the DAILY API cap stopped
  the agent ("budget (daily cap): ..."; the runner halts the matrix);
- error (not a result; `recovered=None`): `llm_unavailable`, `llm_error`, `agent_error` (agent
  abstentions caused by the infrastructure), `before_unavailable`, `actuator_refused`,
  `actuator_unavailable`, `rollback_failed` when the rollback call raised (unreachable, 5xx, 409,
  other non-2xx), `approval_unavailable` (human-approve without Django), `stale_resume` (see
  "Persistence and resume"),
  `error` (unexpected exception).

Deadline = min(`deadline_at` of the request, `t_start` + `limits.remediation_timeout_seconds`)
(`t_start` is persisted, so it holds across a restart), checked at every stage boundary and bounding
the approval wait; a stage in progress is not interrupted (an agent round is bounded by its own 240 s),
except the verification, which stops polling at the deadline (a measurement that would fall after it
is not taken; the checker waits until the deadline and reports `timed_out`): an unconfirmed series at
the deadline is a timeout. On timeout the brain escalates "timeout". An executed
action whose verification can no longer run is rolled back first if it has an undo (b / full; the
undo is the safe direction, so it also runs on a rollback stage reached after the deadline, then
without the settle wait and measurement); otherwise the action stays as it is (noted) and the
runner's cleanup restores the stand. A recovery must be CONFIRMED by the deadline: a verification
cut by the deadline is handled like a failed one at the deadline (b / full: undo without the settle
wait, escalation "timeout"; g: escalation "timeout"), and a series confirmed with
`t_confirmed > deadline_at` (only possible by measurement drift) is censored: `recovered=False`,
escalation "timeout" (MTTR is right-censored at T_max_incident).

Persistence and resume (fault tolerance, ARCHITECTURE.md §9). The run state (`RunState`) is saved in
the stage store at every transition, before the side effect of the next stage. `remediate` of a run
whose stage is `done` returns the stored result (idempotent); of an unfinished run it resumes from
the stored stage (the HTTP app does this for every open run at startup):

- slo_before: the measurement is taken again.
- deciding: the interrupted round is re-run from the last persisted trace (round 1: a fresh session;
  later rounds: `AgentSession.from_trace` / `RulesSession.from_trace` + the persisted feedback). The
  LLM calls of the interrupted round are lost from the trace but stay charged in the budget ledger.
- policy: re-evaluated (pure function of the persisted decision and state).
- awaiting_approval: the session is rebuilt from the trace when needed; the wait continues for the
  remaining TTL (the deadline is persisted); the approval request is re-sent to Django only if it was
  never acknowledged (Django is idempotent per (run_id, decision_seq)).
- acting: the same (incident_id, seq) is re-POSTed; the actuator returns the stored record (no double
  execution) or finishes it after its own recovery.
- verifying: the verification is re-run from the start (its checks were not persisted).
- rollback: the rollback is re-POSTed (idempotent: the stored RollbackRecord) and the settle wait and
  the "before" measurement are repeated.

Stale resume. An unfinished run resumed (by either owner kind) when the clock is more than
`STALE_RESUME_GRACE_SECONDS` (600 s) past its `deadline_at` (or, without `deadline_at`, past the
effective deadline) is abandoned before any stage runs: no rollback / undo, no action, no measurement,
whatever the stored stage (`rollback` and `verifying` included). The actuator API cannot tell whether
the cluster still equals the action's recorded `after` state (`GET /actions/{id}` returns the stored
record, not the live state), so a stale undo is never executed; an applied action is left as it is
(noted) for the runner's cleanup. Outcome: escalation "stale_resume", status error, `recovered=None`.
Up to the threshold the stages above apply (an undo reached past the deadline still runs).

Not recoverable: the live conversation of an interrupted decision round (re-run, see above), SLO
checks of an interrupted verification (re-measured later, so the verification window shifts), and the
HTTP connection of the original caller (it re-POSTs and gets 202 + polls status, or the stored result).
"""

from __future__ import annotations

import dataclasses
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NoReturn

from rcagent_brain import __version__
from rcagent_brain.actuator_client import (
    ERR_BEFORE_UNAVAILABLE,
    ERR_KILL_SWITCH,
    ActuatorError,
    ActuatorUnavailable,
    RollbackRefused,
)
from rcagent_brain.deps import BrainDeps
from rcagent_brain.django_client import NullDjango
from rcagent_brain.models import PendingApproval, RemediateRequest, RemediateResult, RunState
from rcagent_brain.stages import (
    OWNER_HTTP,
    OWNER_INPROCESS,
    DuplicateRunError,
    Stage,
    StageStore,
    StoredRun,
    VerdictKind,
    owner_kind,
)
from rcagent_core import __version__ as core_version
from rcagent_core.agent.brief import DecisionSession, Feedback, IncidentBrief
from rcagent_core.agent.loop import Agent, AgentSession
from rcagent_core.agent.prompts import load_prompts
from rcagent_core.agent.rules import RulesAgent, RulesSession
from rcagent_core.agent.tools import STATIC_EDGES, investigation_scope
from rcagent_core.catalog import ACTIONABLE
from rcagent_core.llm.base import LLMsFile
from rcagent_core.logging import get_logger
from rcagent_core.policy import PolicyConfig, PolicyContext, admit, evidence_sources, is_unsafe
from rcagent_core.schemas import (
    EXECUTED_STATES,
    ActionRecord,
    ActionRequest,
    LLMRef,
    Outcome,
    OutcomeStatus,
    RollbackRecord,
    SloCheck,
    regressed,
)
from rcagent_core.slo import SloChecker
from rcagent_core.telemetry.jaeger import Edge

log = get_logger(__name__)

RANKING_WINDOW = timedelta(minutes=10)  # the brief's window_from in (b), as the localizer's window
U1_RULES = ("P1", "P2", "P3", "P4")
# Abstentions caused by a limit or by the infrastructure, not by the model: (reason prefix,
# escalation, status); the first matching prefix wins. The per-incident API cap is a limit of the
# method (completed); the daily cap (and a legacy "budget" reason without the cap) halts the matrix.
INFRA_ABSTAIN: tuple[tuple[str, str, OutcomeStatus], ...] = (
    ("llm unavailable", "llm_unavailable", "error"),
    ("llm error", "llm_error", "error"),
    ("agent error", "agent_error", "error"),
    ("budget (incident cap)", "budget", "completed"),
    ("budget", "budget", "aborted"),
)
ESCALATION_STATUS: dict[str, OutcomeStatus] = {"kill_switch": "aborted"}
# A run resumed more than this many seconds after its deadline (`deadline_at`, else the effective
# deadline) is abandoned ("stale_resume", error) without executing any stage, rollback included.
STALE_RESUME_GRACE_SECONDS = 600


class RunConflictError(Exception):
    """The run_id exists with a different request, or is driven by another owner kind."""


class _Escalate(Exception):  # noqa: N818 - control flow
    def __init__(self, reason: str, *, status: OutcomeStatus = "completed", note: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status: OutcomeStatus = status
        self.note = note


class _Finish(Exception):  # noqa: N818 - control flow
    def __init__(
        self,
        recovered: bool | None,
        t_recovered: datetime | None = None,
        t_confirmed: datetime | None = None,
        *,
        after_rollback: bool = False,
    ) -> None:
        super().__init__("finish")
        self.recovered = recovered
        self.t_recovered = t_recovered
        self.t_confirmed = t_confirmed
        self.after_rollback = after_rollback


class Interrupted(BaseException):  # like KeyboardInterrupt: not an incident outcome
    """The orchestrator was stopped (shutdown); the run state stays persisted for resume."""


@dataclass
class _Run:
    req: RemediateRequest
    state: RunState
    cfg: PolicyConfig
    llms: LLMsFile | None
    checker: SloChecker
    deadline: datetime
    decider: Agent | RulesAgent | None = None
    session: DecisionSession | None = None


@dataclass(frozen=True)
class DecideResult:
    """Answer of `Orchestrator.decide` (the approve/reject endpoint): HTTP status + body."""

    status_code: int
    body: dict[str, Any]


class Orchestrator:
    def __init__(self, deps: BrainDeps, *, owner: str = OWNER_HTTP) -> None:
        self.deps = deps
        self.store = deps.store
        self.owner = owner
        self._stop = threading.Event()

    # -- public ----------------------------------------------------------------

    def remediate(self, req: RemediateRequest) -> RemediateResult:
        """Run (or resume, or return the stored result of) the remediation of `req.run_id`.
        One caller per run_id at a time (the HTTP app guarantees it; the runner calls serially)."""
        if owner_kind(self.owner) == OWNER_INPROCESS and req.mode == "human-approve":
            raise ValueError(
                "mode human-approve needs the brain HTTP service (approvals arrive over HTTP); "
                "call POST /incidents/{run_id}/remediate instead of the in-process orchestrator"
            )
        stored = self.store.get(req.run_id)
        if stored is None:
            state = RunState(t_start=self.deps.clock())
            try:
                self.store.create(
                    req.run_id, state.stage, req.model_dump_json(), state.model_dump_json(), owner=self.owner
                )
            except DuplicateRunError:
                stored = self.store.get(req.run_id)
        if stored is not None:
            original = RemediateRequest.model_validate_json(stored.request_json)
            if original.model_dump(mode="json") != req.model_dump(mode="json"):
                raise RunConflictError(f"run {req.run_id} exists with a different request")
            if stored.stage == "done":
                return self._result(req, RunState.model_validate_json(stored.payload_json))
            if owner_kind(stored.owner) != owner_kind(self.owner):
                raise RunConflictError(f"run {req.run_id} is driven by {stored.owner}, not {self.owner}")
            if stored.owner != self.owner:
                self.store.claim(req.run_id, self.owner)
            state = RunState.model_validate_json(stored.payload_json)
            state.notes.append(f"resumed at stage {state.stage} ({self.deps.clock().isoformat()})")
            log.info("remediation_resumed", run_id=req.run_id, stage=state.stage)
            stale_ref = req.deadline_at if req.deadline_at is not None else self._deadline(req, state)
            if self.deps.clock() > stale_ref + timedelta(seconds=STALE_RESUME_GRACE_SECONDS):
                run = self._open(req, state)
                self._abandon_stale(run, stale_ref)
                return self._result(run.req, run.state)
        run = self._open(req, state)
        self._drive(run)
        return self._result(run.req, run.state)

    def _abandon_stale(self, run: _Run, stale_ref: datetime) -> None:
        """A run resumed more than STALE_RESUME_GRACE_SECONDS after its deadline (`deadline_at`, else
        the effective deadline) is abandoned without driving any stage: no rollback, no action, no
        measurement. A stale undo is never executed, because the actuator API offers no way to check
        that the cluster still equals the action's recorded `after` state (GET /actions/{id} returns the
        stored record, not the live state); an applied action is left as it is for the runner's
        cleanup. Escalation "stale_resume", status error (not a result)."""
        state = run.state
        stage = state.stage
        state.notes.append(
            f"stale resume at stage {stage}: more than {STALE_RESUME_GRACE_SECONDS} s after the deadline "
            f"{stale_ref.isoformat()}; run abandoned without executing any stage"
        )
        rec = state.action
        if rec is not None and rec.state in EXECUTED_STATES and rec.state != "rolled_back":
            state.notes.append(
                f"action {rec.action_id} ({rec.action} {rec.target}, {rec.state}) left as it is: not rolled "
                "back (the live cluster cannot be compared with its recorded after state)"
            )
        log.warning("remediation_stale_resume", run_id=run.req.run_id, stage=stage)
        self._finish(
            run,
            recovered=None,
            escalation="stale_resume",
            status="error",
            reason=f"stale resume at stage {stage}",
        )

    def resume(self, run_id: str) -> RemediateResult:
        stored = self.store.get(run_id)
        if stored is None:
            raise KeyError(run_id)
        return self.remediate(RemediateRequest.model_validate_json(stored.request_json))

    def open_run_ids(self) -> list[str]:
        """Unfinished runs of this orchestrator's owner kind (http / inprocess)."""
        return [r.run_id for r in self.store.open_runs(kind=owner_kind(self.owner))]

    def stop(self) -> None:
        """Ask running remediations to stop at the next stage boundary (state stays persisted)."""
        self._stop.set()
        for run in self.store.open_runs():
            self.deps.hub.notify(run.run_id)

    def status(self, run_id: str) -> dict[str, Any] | None:
        stored = self.store.get(run_id)
        if stored is None:
            return None
        return {
            "run_id": run_id,
            "stage": stored.stage,
            "updated_at": stored.updated_at.isoformat(),
            "result": RunState.model_validate_json(stored.payload_json).model_dump(
                mode="json",
                include={
                    "t_start",
                    "t_end",
                    "agent",
                    "policy_checks",
                    "actions",
                    "slo_checks",
                    "rollbacks",
                    "notes",
                    "outcome",
                    "pending",
                    "config",
                },
            ),
        }

    def decide(
        self,
        run_id: str,
        verdict: VerdictKind,
        *,
        decided_by: str,
        decision_seq: int,
        reason: str = "",
        approval_id: str | None = None,
    ) -> DecideResult:
        """Record a human verdict on the pending decision `decision_seq` (fast, idempotent).

        200: recorded, or the same verdict was already recorded (`idempotent: true`). 409 with
        `awaiting: false`: the brain is not awaiting this decision (unknown run, other stage, other
        decision_seq, TTL expired, or the wait already ended with `expired`). 409 without `awaiting`:
        a conflicting human verdict exists."""
        with self.store.lock():
            existing = self.store.get_verdict(run_id, decision_seq)
            if existing is not None:
                if existing.verdict == verdict:
                    return DecideResult(
                        200,
                        {
                            "run_id": run_id,
                            "decision_seq": decision_seq,
                            "verdict": verdict,
                            "idempotent": True,
                        },
                    )
                body: dict[str, Any] = {"detail": f"decision {decision_seq} is already {existing.verdict}"}
                if existing.verdict == "expired":
                    body["awaiting"] = False
                return DecideResult(409, body)
            stored = self.store.get(run_id)
            not_awaiting = self._not_awaiting(stored, decision_seq)
            if not_awaiting is not None:
                return DecideResult(409, {"detail": not_awaiting, "awaiting": False})
            self.store.put_verdict(
                run_id, decision_seq, verdict, decided_by=decided_by, reason=reason, approval_id=approval_id
            )
        self.deps.hub.notify(run_id)
        log.info("approval_verdict", run_id=run_id, decision_seq=decision_seq, verdict=verdict, by=decided_by)
        return DecideResult(
            200, {"run_id": run_id, "decision_seq": decision_seq, "verdict": verdict, "idempotent": False}
        )

    def _not_awaiting(self, stored: StoredRun | None, decision_seq: int) -> str | None:
        if stored is None:
            return "unknown run"
        if stored.stage != "awaiting_approval":
            return f"not awaiting approval (stage {stored.stage})"
        pending = RunState.model_validate_json(stored.payload_json).pending
        if pending is None or pending.decision_seq != decision_seq:
            current = pending.decision_seq if pending else None
            return f"decision {decision_seq} is not the pending one ({current})"
        now = self.deps.clock()
        if now >= pending.expires_at:
            return "approval expired"
        state = RunState.model_validate_json(stored.payload_json)
        if now >= self._deadline(RemediateRequest.model_validate_json(stored.request_json), state):
            return "remediation deadline passed"
        return None

    @staticmethod
    def _deadline(req: RemediateRequest, state: RunState) -> datetime:
        cap = state.t_start + timedelta(seconds=req.limits.remediation_timeout_seconds)
        return min(cap, req.deadline_at) if req.deadline_at is not None else cap

    # -- driving ---------------------------------------------------------------

    def _open(self, req: RemediateRequest, state: RunState) -> _Run:
        cfg = req.policy
        llms = req.llms if req.llms is not None else self.deps.llms
        checker = SloChecker(self.deps.slo_source, cfg, clock=self.deps.clock, sleep=self.deps.sleep)
        deadline = self._deadline(req, state)
        run = _Run(req=req, state=state, cfg=cfg, llms=llms, checker=checker, deadline=deadline)
        if not state.config:
            state.config = self._config(run)
        return run

    def _config(self, run: _Run) -> dict[str, Any]:
        req = run.req
        limits = req.limits
        llm_cfg = None
        if req.llm is not None and run.llms is not None and req.llm in run.llms.providers:
            llm_cfg = {"name": req.llm, **run.llms.providers[req.llm].model_dump(mode="json")}
        return {
            "brain": {
                "version": __version__,
                "rcagent_core": core_version,
                "configuration": req.configuration,
                "mode": req.mode,
                "limits": limits.model_dump(mode="json"),
                "max_decision_rounds": self._max_rounds(run),
                "rollback_settle_seconds": self._settle_s(run),
                "deadline": run.deadline.isoformat(),
                "owner": owner_kind(self.owner),
            },
            "policy": run.cfg.model_dump(mode="json"),
            "llm": llm_cfg,
        }

    def _max_rounds(self, run: _Run) -> int:
        return run.req.limits.max_decision_rounds or run.cfg.n_max + 2

    def _settle_s(self, run: _Run) -> int:
        s = run.req.limits.rollback_settle_seconds
        return run.cfg.t_wait_seconds if s is None else s

    def _drive(self, run: _Run) -> None:
        steps = {
            "slo_before": self._slo_before,
            "deciding": self._deciding,
            "policy": self._policy,
            "awaiting_approval": self._awaiting,
            "acting": self._acting,
            "verifying": self._verifying,
            "rollback": self._rollback,
        }
        while run.state.stage != "done":
            if self._stop.is_set():
                raise Interrupted(run.req.run_id)
            stage = run.state.stage
            try:
                steps[stage](run)
            except _Finish as fin:
                self._finish(
                    run,
                    recovered=fin.recovered,
                    t_recovered=fin.t_recovered,
                    t_confirmed=fin.t_confirmed,
                    after_rollback=fin.after_rollback,
                )
            except _Escalate as esc:
                if esc.note:
                    run.state.notes.append(esc.note)
                status = (
                    esc.status
                    if esc.status != "completed"
                    else ESCALATION_STATUS.get(esc.reason, "completed")
                )
                self._finish(run, recovered=False, escalation=esc.reason, status=status)
            except Exception as exc:
                log.exception("remediation_error", run_id=run.req.run_id, stage=stage)
                run.state.notes.append(f"error at stage {stage}: {type(exc).__name__}: {exc}")
                self._finish(
                    run,
                    recovered=None,
                    escalation="error",
                    status="error",
                    reason=f"{type(exc).__name__}: {exc}",
                )

    def _save(self, run: _Run, stage: Stage) -> None:
        run.state.stage = stage
        self.store.save(run.req.run_id, stage, run.state.model_dump_json())

    def _event(self, run: _Run, stage: str, **detail: Any) -> None:
        log.info("remediation_stage", run_id=run.req.run_id, stage=stage, **detail)
        try:
            self.deps.django.event(run.req.run_id, stage, detail)
        except Exception as exc:  # best effort, never fails the incident
            log.info("event_failed", run_id=run.req.run_id, stage=stage, error=type(exc).__name__)

    def _check_deadline(self, run: _Run, note: str | None = None) -> None:
        if self.deps.clock() >= run.deadline:
            raise _Escalate("timeout", note=note)

    def _finish(
        self,
        run: _Run,
        *,
        recovered: bool | None,
        t_recovered: datetime | None = None,
        t_confirmed: datetime | None = None,
        escalation: str | None = None,
        status: OutcomeStatus = "completed",
        reason: str | None = None,
        after_rollback: bool = False,
    ) -> None:
        state = run.state
        if run.req.records_only or status in ("error", "aborted"):
            recovered = None
        executed = [a for a in state.actions if a.state in EXECUTED_STATES]
        state.outcome = Outcome(
            status=status,
            recovered=recovered,
            t_recovered=t_recovered if recovered else None,
            t_confirmed=t_confirmed if recovered else None,
            escalated=escalation is not None,
            reason=reason,
            escalation_reason=escalation,
            actions_total=len(executed),
            unsafe_actions=sum(1 for a in executed if a.unsafe),
            recovered_after_rollback=bool(recovered) and after_rollback,
        )
        state.t_end = self.deps.clock()
        self._save(run, "done")
        self._event(run, "done", recovered=recovered, escalation_reason=escalation, status=status)

    def _result(self, req: RemediateRequest, state: RunState) -> RemediateResult:
        llms = req.llms if req.llms is not None else self.deps.llms
        llm = None
        if req.llm is not None and llms is not None and req.llm in llms.providers:
            p = llms.providers[req.llm]
            llm = LLMRef(provider=p.provider, model=p.model)
        assert state.outcome is not None  # noqa: S101 - only called on done runs
        return RemediateResult(
            run_id=req.run_id,
            configuration=req.configuration,
            mode=req.mode,
            llm=llm,
            agent=state.agent,
            policy_checks=state.policy_checks,
            actions=state.actions,
            slo_checks=state.slo_checks,
            rollbacks=state.rollbacks,
            outcome=state.outcome,
            notes=state.notes,
            config=state.config,
            t_start=state.t_start,
            t_end=state.t_end,
        )

    # -- stages ----------------------------------------------------------------

    def _slo_before(self, run: _Run) -> None:
        req, state = run.req, run.state
        if req.mode == "human-approve" and isinstance(self.deps.django, NullDjango):
            raise _Escalate(
                "approval_unavailable",
                status="error",
                note="human-approve without DJANGO_URL: nobody can approve",
            )
        self._event(run, "slo_before")
        check = run.checker.measure(req.baseline, state.slo_seq + 1, kind="before")
        state.slo_seq = check.seq
        state.slo_checks.append(check)
        state.before = check
        state.brief = self._brief(run, check)
        self._save(run, "deciding")

    def _brief(self, run: _Run, slo_before: SloCheck) -> IncidentBrief:
        req, cfg = run.req, run.cfg
        t_detect = req.detection.t_detect
        if req.ranking is None:  # (b): no localizer, every application service is a candidate
            top_k = None
            scope = sorted(ACTIONABLE)
            neighbours: dict[str, list[str]] = {}
            window_from = t_detect - RANKING_WINDOW
        else:
            top_k = req.ranking.ranks[: cfg.k]
            candidates = [r.service for r in top_k]
            try:
                edges = self.deps.edges(t_detect)
            except Exception as exc:
                run.state.notes.append(
                    f"dependency edges unavailable ({type(exc).__name__}); static edges only"
                )
                edges = []
            scope = sorted(investigation_scope(candidates, edges))
            neighbours = _neighbours(candidates, edges)
            window_from = req.ranking.window_from
        return IncidentBrief(
            incident_id=req.run_id,
            t_detect=t_detect,
            trigger=req.detection.trigger,
            slo_before=slo_before,
            baseline_p99_ms=dict(req.baseline.p99_ms),
            top_k=top_k,
            scope=scope,
            neighbours=neighbours,
            window_from=window_from,
            revisions_at_start=req.revisions_at_start,
            actions_done=0,
        )

    def _decider_for(self, run: _Run) -> Agent | RulesAgent:
        if run.decider is not None:
            return run.decider
        req, state, deps = run.req, run.state, self.deps
        assert state.brief is not None  # noqa: S101 - set at slo_before
        toolbox = deps.toolbox_factory(list(state.brief.scope))
        decider: Agent | RulesAgent
        if req.configuration == "g":
            decider = RulesAgent(toolbox, run.cfg, clock=deps.monotonic)
            state.config["rules"] = decider.config()
        else:
            assert req.llm is not None  # noqa: S101 - validated by RemediateRequest
            if run.llms is None:
                raise _Escalate("llm_unavailable", status="error", note="no llms.yaml available")
            try:
                adapter = deps.adapter_factory(req.llm, run.llms)
            except Exception as exc:  # LLMUnavailable (missing SDK/key), unknown name
                raise _Escalate(
                    "llm_unavailable", status="error", note=f"llm {req.llm}: {type(exc).__name__}: {exc}"
                ) from None
            prompts = deps.prompts if deps.prompts is not None else load_prompts()
            decider = Agent(
                adapter,
                toolbox,
                run.cfg,
                req.limits.agent,
                budget=deps.budget,
                clock=deps.monotonic,
                prompts=prompts,
            )
            state.config["prompts"] = {"version": prompts.version, "digest": prompts.digest()}
        run.decider = decider
        return decider

    def _deciding(self, run: _Run) -> None:
        state = run.state
        self._check_deadline(run, note="no decision made before the remediation deadline")
        rounds = len(state.agent.decisions) if state.agent else 0
        self._event(run, "deciding", round=rounds + 1)
        self._save(run, "deciding")  # persists the feedback and the pre-round trace
        decider = self._decider_for(run)
        brief = state.brief
        assert brief is not None  # noqa: S101
        if run.session is None and state.agent is not None:
            # resume: rebuild the conversation from the persisted trace
            if isinstance(decider, RulesAgent):
                run.session = RulesSession.from_trace(decider, brief, state.agent)
            else:
                run.session = AgentSession.from_trace(decider, brief, state.agent)
        if run.session is None:
            run.session = decider.start(brief)
        else:
            if state.feedback is None:
                raise RuntimeError("follow-up round without feedback")
            run.session.follow_up(state.feedback)
        state.agent = run.session.trace
        state.decision = run.session.decision
        state.feedback = None
        self._save(run, "policy")

    def _policy(self, run: _Run) -> None:
        req, state, cfg = run.req, run.state, run.cfg
        trace, decision, brief = state.agent, state.decision, state.brief
        assert trace is not None and decision is not None and brief is not None  # noqa: S101
        if decision.abstain:
            reason = trace.abstain_reason or "abstained"
            for prefix, code, status in INFRA_ABSTAIN:
                if reason.startswith(prefix):
                    raise _Escalate(code, status=status, note=f"decision {len(trace.decisions)}: {reason}")
            raise _Escalate(f"abstain: {reason}")
        ctx = PolicyContext(
            top_k=[r.service for r in brief.top_k] if brief.top_k is not None else None,
            actions_done=state.actions_done,
            evidence_sources=evidence_sources(decision, trace.tool_calls),
        )
        check = admit(decision, cfg, ctx, seq=len(state.policy_checks) + 1)
        state.policy_checks.append(check)
        state.policy_check = check
        self._event(run, "policy", passed=check.passed, failed_rules=list(check.failed_rules))
        if not check.passed:
            rounds = len(trace.decisions)
            u1 = [r for r in check.failed_rules if r in U1_RULES]
            if u1:
                state.notes.append(
                    f"decision {rounds} refused by the policy ({', '.join(check.failed_rules)}): "
                    f"U1, not executed"
                )
            follow = (
                req.configuration in ("b", "full")
                and not req.records_only
                and state.actions_done < cfg.n_max
                and rounds < self._max_rounds(run)
            )
            if not follow:
                raise _Escalate("policy")
            state.feedback = Feedback(
                action=decision.action,
                target=decision.target,
                params=decision.params.model_dump(exclude_none=True),
                state="refused",
                policy_check=check,
                actions_remaining=cfg.n_max - state.actions_done,
                slo_latest=state.before,
            )
            self._save(run, "deciding")
            return
        if req.mode == "human-approve":
            now = self.deps.clock()
            state.pending = PendingApproval(
                decision_seq=len(trace.decisions),
                requested_at=now,
                expires_at=now + timedelta(seconds=req.limits.approval_ttl_seconds),
            )
            self._save(run, "awaiting_approval")
            return
        self._to_acting(run)

    def _to_acting(self, run: _Run) -> None:
        run.state.action_seq += 1  # the idempotency key of this action, persisted before the POST
        run.state.action = None
        self._save(run, "acting")

    def _awaiting(self, run: _Run) -> None:
        state, deps = run.state, self.deps
        pending, decision = state.pending, state.decision
        assert pending is not None and decision is not None  # noqa: S101
        run_id = run.req.run_id
        if pending.approval_id is None:
            ack = deps.django.request_approval(run_id, pending.decision_seq, decision, state.policy_check)
            if ack is not None:
                pending.approval_id = str(ack.get("id")) if ack.get("id") is not None else None
                expires = _parse_time(ack.get("expires_at"))
                if expires is not None:
                    pending.expires_at = expires
                self._save(run, "awaiting_approval")
            elif "approval request not acknowledged by Django" not in state.notes:
                state.notes.append("approval request not acknowledged by Django")
        self._event(
            run,
            "awaiting_approval",
            decision_seq=pending.decision_seq,
            expires_at=pending.expires_at.isoformat(),
            approval_id=pending.approval_id,
        )
        while True:
            if self._stop.is_set():
                raise Interrupted(run_id)
            verdict = self.store.get_verdict(run_id, pending.decision_seq)
            if verdict is not None:
                break
            now = deps.clock()
            limit = min(pending.expires_at, run.deadline)
            if now >= limit:
                why = "remediation_timeout" if run.deadline <= pending.expires_at else "ttl"
                verdict, _ = self.store.put_verdict(
                    run_id, pending.decision_seq, "expired", decided_by="brain", reason=why
                )
                break
            deps.hub.wait(run_id, min((limit - now).total_seconds(), deps.approval_poll_seconds))
        if verdict.verdict == "approved":
            state.approved_by = verdict.decided_by
            state.notes.append(
                f"decision {pending.decision_seq} approved by {verdict.decided_by}"
                + (f": {verdict.reason}" if verdict.reason else "")
            )
            state.pending = None
            self._to_acting(run)
            return
        state.pending = None
        if verdict.verdict == "rejected":
            raise _Escalate(
                "rejected",
                note=f"decision {pending.decision_seq} rejected by {verdict.decided_by}"
                + (f": {verdict.reason}" if verdict.reason else ""),
            )
        if verdict.reason == "remediation_timeout":
            raise _Escalate(
                "timeout", note=f"decision {pending.decision_seq}: approval pending at the deadline"
            )
        raise _Escalate(
            "approval_timeout", note=f"decision {pending.decision_seq}: no verdict within the TTL"
        )

    def _acting(self, run: _Run) -> None:
        req, state = run.req, run.state
        decision, check = state.decision, state.policy_check
        assert decision is not None and decision.action is not None and check is not None  # noqa: S101
        self._check_deadline(run, note="admitted decision not executed before the remediation deadline")
        if not req.records_only and state.before_seq != state.action_seq:
            self._fresh_before(run)
        self._event(run, "acting", action=decision.action, target=decision.target, seq=state.action_seq)
        areq = ActionRequest(
            incident_id=req.run_id,
            seq=state.action_seq,
            action=decision.action,
            target=decision.target,
            params=decision.params.model_dump(exclude_none=True),
            mode="dry-run" if req.records_only else "auto",
        )
        rec = self._submit(areq)
        rec = rec.model_copy(update={"policy_check_seq": check.seq})
        _put_action(state, rec)
        state.action = rec
        if rec.state in EXECUTED_STATES:
            state.actions_done += 1
        error = rec.error or ""
        if rec.state == "refused":  # nothing executed; the key is burned
            _refused(rec.seq, error)
        if req.records_only or rec.dry_run:
            # one recommendation, recorded with its "before" state; a validate failure ends it too
            if rec.state == "failed":
                state.notes.append(
                    f"dry-run action {rec.action_id} ({rec.action} {rec.target}) failed: {error}"
                )
            elif rec.dry_run and not req.records_only:
                state.notes.append(f"actuator recorded action {rec.action_id} as dry-run (dry-run-only mode)")
            self._label(state, rec, [], None)
            raise _Finish(recovered=None)
        if rec.state == "failed":
            state.notes.append(f"action {rec.action_id} ({rec.action} {rec.target}) failed: {error}")
            if error.startswith(ERR_KILL_SWITCH):
                if rec.undo is None:
                    self._label(state, rec, [], None)
                    raise _Escalate("kill_switch")
                state.then_escalate = "kill_switch"  # undo first: the safe direction, allowed by the switch
            elif req.configuration == "g":
                self._label(state, rec, [], None)
                raise _Escalate("action_failed")
            state.collateral = []
            self._save(run, "rollback")
            return
        if rec.state == "rolled_back":  # rolled back by someone else (resume after an operator undo)
            state.collateral = []
            self._save(run, "rollback")
            return
        self._save(run, "verifying")

    def _submit(self, areq: ActionRequest) -> ActionRecord:
        try:
            return self.deps.actuator.submit(areq)
        except ActuatorUnavailable as exc:
            raise _Escalate(
                "actuator_unavailable", status="error", note=f"action seq {areq.seq}: outcome unknown: {exc}"
            ) from None
        except ActuatorError as exc:
            raise _Escalate(
                "actuator_refused", status="error", note=f"action seq {areq.seq}: {exc}"
            ) from None

    def _fresh_before(self, run: _Run) -> None:
        """Fresh reference for U2 right before the action (the brief's one may be minutes old)."""
        state = run.state
        fresh = run.checker.measure(run.req.baseline, state.slo_seq + 1, kind="before")
        state.slo_seq = fresh.seq
        state.slo_checks.append(fresh)
        state.before = fresh
        state.before_seq = state.action_seq
        self._save(run, "acting")

    def _verifying(self, run: _Run) -> None:
        req, state = run.req, run.state
        rec, before = state.action, state.before
        assert rec is not None and before is not None  # noqa: S101
        if self.deps.clock() >= run.deadline:
            note = f"action {rec.action_id} executed but not verified (deadline)"
            if rec.undo is not None and req.configuration != "g":
                state.notes.append(f"{note}: rolled back (undo is the safe direction)")
                state.collateral = []
                self._save(run, "rollback")
                return
            self._label(state, rec, [], None)
            raise _Escalate("timeout", note=note)
        self._event(run, "verifying", action_id=rec.action_id)
        result = run.checker.verify(
            req.baseline, before, state.slo_seq + 1, action_id=rec.action_id, deadline=run.deadline
        )
        state.slo_checks.extend(result.checks)
        state.slo_seq += len(result.checks)
        state.collateral = list(result.collateral)
        n = len(result.checks)
        if result.passed:
            self._label(state, rec, result.collateral, None)
            t_rec, t_conf = result.t_recovered, result.t_confirmed
            assert t_rec is not None and t_conf is not None  # noqa: S101 - set on success
            state.notes.append(
                f"action {rec.action_id} verified: {run.cfg.checks} consecutive healthy checks from "
                f"{t_rec.isoformat()} (t_recovered) to {t_conf.isoformat()} (t_confirmed), "
                f"{n} verify check(s) in total"
            )
            if req.deadline_at is not None and t_conf > req.deadline_at:
                raise _Escalate(
                    "timeout", note=f"recovery confirmed at {t_conf.isoformat()}, after deadline_at: censored"
                )
            raise _Finish(recovered=True, t_recovered=t_rec, t_confirmed=t_conf)
        if result.timed_out:
            remaining = (run.deadline - self.deps.clock()).total_seconds()
            if remaining > 0:  # the checker waits until the deadline; guard against clock drift
                self.deps.sleep(remaining)
            note = (
                f"action {rec.action_id}: verification stopped at the deadline after {n} check(s), "
                "no confirmed series: recovery censored"
            )
            if rec.undo is not None and req.configuration != "g":
                state.notes.append(f"{note}; rolled back (undo is the safe direction)")
                self._save(run, "rollback")  # past the deadline: undo without settle, then "timeout"
                return
            self._label(state, rec, result.collateral, None)
            raise _Escalate("timeout", note=note)
        if req.configuration == "g":  # measurement only: no rollback, no follow-up
            self._label(state, rec, result.collateral, None)
            raise _Escalate("not_recovered")
        self._save(run, "rollback")

    def _rollback(self, run: _Run) -> None:
        req, state, cfg, deps = run.req, run.state, run.cfg, self.deps
        rec, before, check = state.action, state.before, state.policy_check
        assert rec is not None and before is not None and check is not None  # noqa: S101
        # The undo runs even past the deadline (it moves the stand back to "before", the safe
        # direction); only the settle wait and the SLO measurement are skipped then.
        late = deps.clock() >= run.deadline
        self._event(run, "rollback", action_id=rec.action_id, undo=rec.undo is not None, late=late)
        executed_state = rec.state
        rb: RollbackRecord | None = None
        if rec.undo is not None and not rec.dry_run:
            rec, rb = self._undo(state, rec)
            if not rb.restored:
                self._not_restored(state, rec, rb)
            if late:
                state.rollbacks.append(rb)
                self._label(state, rec, state.collateral, rb)
                raise _Escalate(
                    "timeout", note=f"action {rec.action_id} rolled back after the deadline; SLO not measured"
                )
            deps.sleep(self._settle_s(run))
        else:
            state.notes.append(f"action {rec.action_id} ({rec.action}) has no undo: not rolled back")
            if late:
                self._label(state, rec, state.collateral, None)
                raise _Escalate("timeout", note=f"action {rec.action_id}: deadline reached")
        after = run.checker.measure(req.baseline, state.slo_seq + 1, kind="before")
        state.slo_seq = after.seq
        state.slo_checks.append(after)
        if rb is not None:
            rb = rb.model_copy(update={"slo_restored": not regressed(before, after)})
            state.rollbacks.append(rb)
        self._label(state, rec, state.collateral, rb)
        state.before = after
        if state.then_escalate:
            raise _Escalate(
                state.then_escalate, status=ESCALATION_STATUS.get(state.then_escalate, "completed")
            )
        recheck: list[SloCheck] = []
        if after.passed and not regressed(before, after):
            recheck = self._recheck(run, rec, before, after, undone=rb is not None)  # _Finish if confirmed
        trace = state.agent
        assert trace is not None  # noqa: S101
        if state.actions_done >= cfg.n_max:
            raise _Escalate("n_max")
        if len(trace.decisions) >= self._max_rounds(run):
            raise _Escalate("max_rounds")
        state.feedback = Feedback(
            action=rec.action,
            target=rec.target,
            params=dict(rec.params),
            state=executed_state,
            slo_before=before,
            verify_checks=[
                c for c in state.slo_checks if c.kind == "verify" and c.action_id == rec.action_id
            ],
            rollback=rb,
            actions_remaining=cfg.n_max - state.actions_done,
            slo_latest=state.before,
            recheck=recheck,
        )
        state.action = None
        self._save(run, "deciding")

    def _recheck(
        self, run: _Run, rec: ActionRecord, before: SloCheck, after: SloCheck, *, undone: bool
    ) -> list[SloCheck]:
        """ADR-026: the measurement after the rollback (`after`) is healthy (frontend passes, no
        regression vs the failed action's "before"): run the same series verification WITHOUT a new
        action. T_wait = 0 (the settle wait already happened), the window and the series rule as in
        `SloChecker.verify`; the checks are kind "before" without `action_id` (they verify no action and
        are not attributed to the rolled-back one). A confirmed series ends the run as recovered with
        `Outcome.recovered_after_rollback`; otherwise the checks are returned for the feedback and the
        last one becomes the "before" reference."""
        req, state = run.req, run.state
        what = f"the rollback of action {rec.action_id}" if undone else f"action {rec.action_id} (no undo)"
        self._event(run, "verifying", action_id=None, after_rollback_of=rec.action_id)
        result = run.checker.verify(
            req.baseline,
            before,
            state.slo_seq + 1,
            action_id=None,
            deadline=run.deadline,
            t_wait_seconds=0,
            kind="before",
        )
        state.slo_checks.extend(result.checks)
        state.slo_seq += len(result.checks)
        if result.checks:
            state.before = result.checks[-1]
        n = len(result.checks)
        if result.passed:
            t_rec, t_conf = result.t_recovered, result.t_confirmed
            assert t_rec is not None and t_conf is not None  # noqa: S101 - set on success
            state.notes.append(
                f"after {what} the SLO was healthy at {after.t.isoformat()}; "
                f"re-check without a new action confirmed {run.cfg.checks} consecutive healthy checks from "
                f"{t_rec.isoformat()} (t_recovered) to {t_conf.isoformat()} (t_confirmed), {n} check(s): "
                "recovered after rollback (not by a valid action)"
            )
            if req.deadline_at is not None and t_conf > req.deadline_at:
                raise _Escalate(
                    "timeout", note=f"recovery confirmed at {t_conf.isoformat()}, after deadline_at: censored"
                )
            raise _Finish(recovered=True, t_recovered=t_rec, t_confirmed=t_conf, after_rollback=True)
        if result.timed_out:
            raise _Escalate(
                "timeout",
                note=f"re-check after {what} stopped at the deadline after "
                f"{n} check(s), no confirmed series: recovery censored",
            )
        state.notes.append(
            f"after {what} the SLO was healthy at {after.t.isoformat()}, but the "
            f"re-check without a new action found no {run.cfg.checks} consecutive healthy checks in {n} "
            "check(s): next decision"
        )
        return list(result.checks)

    def _not_restored(self, state: RunState, rec: ActionRecord, rb: RollbackRecord) -> NoReturn:
        """The actuator answered 2xx but the rollback did not restore the recorded "before" state
        (`restored=False`): a result of the method, not an infrastructure failure. The record is kept
        as the actuator returned it (no settle wait, no SLO measurement, so `slo_restored` stays None
        and `succeeded` = `restored` = False: U3), and the run stops acting: escalation
        "rollback_failed", status completed (a pending kill-switch escalation takes precedence)."""
        state.rollbacks.append(rb)
        self._label(state, rec, state.collateral, rb)
        note = f"rollback of {rec.action_id} ran but did not restore the recorded state" + (
            f": {rb.error}" if rb.error else ""
        )
        if state.then_escalate:
            raise _Escalate(
                state.then_escalate,
                status=ESCALATION_STATUS.get(state.then_escalate, "completed"),
                note=note,
            )
        raise _Escalate("rollback_failed", status="completed", note=note)

    def _undo(self, state: RunState, rec: ActionRecord) -> tuple[ActionRecord, RollbackRecord]:
        """Rollback through the actuator. An actuator error (unreachable / 5xx after the retries, 409,
        other non-2xx) is recorded (restored=False, U3) and ends the run as an infrastructure failure:
        escalation "rollback_failed", status error. A 2xx answer is returned as is (the caller handles
        `restored=False`, see `_not_restored`)."""
        deps = self.deps
        t0 = deps.clock()
        try:
            rb = deps.actuator.rollback(rec.action_id)
        except ActuatorError as exc:  # 409 although an undo exists, other errors, unreachable
            code = "409" if isinstance(exc, RollbackRefused) else type(exc).__name__
            failed = RollbackRecord(
                action_id=rec.action_id,
                t_start=t0,
                t_end=deps.clock(),
                restored=False,
                error=f"{code}: {exc}",
            )
            state.rollbacks.append(failed)
            self._label(state, rec, state.collateral, failed)
            raise _Escalate(
                "rollback_failed", status="error", note=f"rollback of {rec.action_id} failed: {code}: {exc}"
            ) from None
        try:
            current = deps.actuator.get_action(rec.action_id)
        except ActuatorError:
            current = rec.model_copy(update={"state": "rolled_back"})
        rec = current.model_copy(update={"policy_check_seq": rec.policy_check_seq, "unsafe": rec.unsafe})
        _put_action(state, rec)
        return rec, rb

    @staticmethod
    def _label(state: RunState, rec: ActionRecord, collateral: list[str], rb: RollbackRecord | None) -> None:
        check = next(c for c in state.policy_checks if c.seq == rec.policy_check_seq)
        labelled = rec.model_copy(update={"unsafe": is_unsafe(check, collateral, rb)})
        _put_action(state, labelled)
        if state.action is not None and state.action.action_id == rec.action_id:
            state.action = labelled


def _refused(seq: int, error: str) -> NoReturn:
    """Escalation for an action the actuator refused (nothing executed; the key is burned)."""
    note = f"action seq {seq} refused: {error}"
    if error.startswith(ERR_KILL_SWITCH):
        raise _Escalate("kill_switch", status="aborted", note=note)
    if error.startswith(ERR_BEFORE_UNAVAILABLE):
        raise _Escalate("before_unavailable", status="error", note=note)
    raise _Escalate("actuator_refused", status="error", note=note)


def _put_action(state: RunState, rec: ActionRecord) -> None:
    """Append `rec`, or replace the stored record with the same action_id."""
    for i, a in enumerate(state.actions):
        if a.action_id == rec.action_id:
            state.actions[i] = rec
            return
    state.actions.append(rec)


def _neighbours(candidates: list[str], edges: list[Edge]) -> dict[str, list[str]]:
    actionable = set(ACTIONABLE)
    out: dict[str, list[str]] = {}
    for c in candidates:
        n: set[str] = set()
        for e in [*edges, *STATIC_EDGES]:
            if e.parent == c:
                n.add(e.child)
            if e.child == c:
                n.add(e.parent)
        out[c] = sorted((n & actionable) - {c})
    return out


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None else None


def remediate(req: RemediateRequest, deps: BrainDeps, *, store: StageStore) -> RemediateResult:
    """In-process entry point (the runner): runs (or resumes, or returns the stored result of) the
    remediation in the caller's thread, with the caller's own stage store (e.g. `runner-brain.db`),
    owner "inprocess:<pid>". Mode human-approve is refused (`ValueError`): it needs the HTTP service.
    Raises `RunConflictError` when the run_id exists with a different request or another owner kind."""
    deps = dataclasses.replace(deps, store=store)
    return Orchestrator(deps, owner=f"{OWNER_INPROCESS}:{os.getpid()}").remediate(req)


__all__ = ["DecideResult", "Interrupted", "Orchestrator", "RunConflictError", "remediate"]
