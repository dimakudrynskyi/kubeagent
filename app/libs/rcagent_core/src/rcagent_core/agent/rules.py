"""Configuration (g): deterministic rules on the localizer's top candidate, no LLM
(docs/ARCHITECTURE.md §7.3), with the same session interface as the LLM agent
(`RulesAgent.start(brief)`, `session.follow_up(feedback)`, `session.trace`).

Each decision round makes two read-only tool calls on the current candidate through the same tool
box as the agent, records them as `ToolCall`s (seqs continue over the incident: 1-2, then 3-4, ...)
and cites them in `evidence` (`#<seq>`), so `policy.evidence_sources` resolves them to the families
metrics + pods and P5 is checked exactly as for the agent:

1. `get_service_metrics(service, window_min=1)`;
2. `get_pod_status(service)`.

Rule inputs (fields of those results):

- CPU "≥ 0.8 of the limit sustained ≥ 2 min": `cpu_fraction_of_limit.window.min` of the
  1-minute call ≥ `CPU_THRESHOLD`. The tool's window series is, per 15 s step over the last
  `CPU_WINDOW_MIN` = 1 min, the hottest pod's CPU usage as a 1 m rate (the average over the minute
  before each sample) as a fraction of its limit. The samples' rate windows together cover the last
  ~2 min, so a minimum ≥ 0.8 means every 1-minute average within the last 2 minutes was ≥ 0.8
  (sustained on 1-minute averages, not instantaneous).
- memory "≥ 0.8 of the limit": `memory_fraction_of_limit.now` (the hottest live pod's working set
  as a fraction of its limit, last sample) ≥ `MEM_THRESHOLD`.
- OOMKilled: any pod with `last_terminated_reason == "OOMKilled"` (the reason of the container's
  last termination; it stays until the pod is replaced).
- "Deployment revision changed within the incident": `deployment.revision` (as int) differs from
  `brief.revisions_at_start[service]`, the revision the runner snapshotted for every Deployment
  right before the injection (observable change-management data, not the ground truth: the
  snapshot covers all services and says nothing about which one is faulty). Revision comparison is
  exact; rollout timestamps are not usable as the primary signal because the runner's cleanup
  rollout restart (ADR-018) of the previous run can end only ~60 s before the next injection
  (measured; the baseline is reused from `BaselineCache`), well inside any time window that must
  also contain the injected rollout.
  Fallback, only when the snapshot is missing (None, or no entry for the service):
  `deployment.last_rollout_time` (the Progressing condition's lastUpdateTime) ≥
  `brief.t_detect - rollout_lookback_s - ROLLOUT_SLACK_S`, with `rollout_lookback_s` =
  `ROLLOUT_LOOKBACK_S` = 300 s = the detector timeout (t_inject ≥ t_detect - 300 s, so the injected
  rollout is inside) and 5 s of slack for the 1-s resolution of Kubernetes timestamps. This fallback
  can misfire on a recent cleanup rollout of the same service; the trace records which basis was used
  (`rollout_basis` of the decision entry).

Order of the checks (first match wins) and the decision:

1. recent rollout → `rollback_deployment`, hypothesis `bad_release`. Most specific: it observes the
   change itself, and a bad release can also produce the symptoms below (crashes, OOM kills, CPU
   spikes), which would otherwise mask it.
2. OOMKilled or memory ≥ 0.8 → `restart_pod`, hypothesis `oom` (when OOMKilled) or
   `memory_pressure`. Checked before CPU because OOM kills and restart storms also drive CPU up
   (container start-up), while CPU saturation does not raise memory.
3. CPU ≥ 0.8 for ≥ 2 min → `scale_up` with `delta=1`, hypothesis `cpu_saturation` (the replica
   ceiling `max_replicas` is enforced by the actuator).
4. otherwise → `restart_pod`, hypothesis `network_delay`: of the four fault types only the network
   delay leaves CPU, memory and the Deployment unchanged, and `restart_pod` is its only Allowed
   action (`net_delay: [restart_pod]`).

`confidence` is 1.0 (rules have no uncertainty estimate). A failed tool call leaves its inputs
unknown (no rule fires on them) and its citation counts for nothing, so P5 refuses the decision.
No tokens, no cost, no LLM.

Follow-up: after a failed or refused action the next round applies the same rules to the next
candidate of the top-k (rank 2, then rank 3); when the candidates are exhausted, or no actions
remain (`feedback.actions_remaining <= 0`), the round abstains.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from rcagent_core.agent.brief import Feedback, IncidentBrief
from rcagent_core.agent.loop import Role, ToolProvider, safe_tool_call
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import (
    ActionName,
    ActionParams,
    AgentTrace,
    Decision,
    LLMTurn,
    ToolCall,
)

RULES_PROVIDER = "rules"
ROLLOUT_LOOKBACK_S = 300  # = detector timeout; time fallback only, see the module docstring
ROLLOUT_SLACK_S = 5  # 1-s resolution of Kubernetes timestamps
RULES_VERSION = "rules-v1"
CPU_THRESHOLD = 0.8  # fraction of the CPU limit
CPU_WINDOW_MIN = 1  # window_min of the metrics call: 15-s samples of a 1-m rate ≈ the last 2 min
MEM_THRESHOLD = 0.8  # fraction of the memory limit
OOM_REASON = "OOMKilled"


def _get(data: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        return None
    return t if t.tzinfo is not None else t.replace(tzinfo=UTC)


def _fmt(value: float | None) -> str:
    return "no data" if value is None else f"{value:.3f}"


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None


def decide(
    service: str,
    metrics: dict[str, Any],
    pods: dict[str, Any],
    *,
    revision_at_start: int | None,
    rollout_since: datetime,
    seq_metrics: int,
    seq_pods: int,
) -> tuple[Decision, str, str]:
    """Apply the rules to the parsed results of the two tool calls; returns the decision, the name
    of the rule that fired and the rollout basis ("revision" or "time"). `metrics`/`pods` are
    `{"error": ...}` when a call failed. A rollout is a revision different from
    `revision_at_start`; only when that is None, a rollout at or after `rollout_since`."""
    cpu_min = _float(_get(metrics, "cpu_fraction_of_limit", "window", "min"))
    cpu_now = _float(_get(metrics, "cpu_fraction_of_limit", "now"))
    mem_now = _float(_get(metrics, "memory_fraction_of_limit", "now"))
    pod_rows = _get(pods, "pods")
    oom = sorted(
        str(p.get("name"))
        for p in (pod_rows if isinstance(pod_rows, list) else [])
        if isinstance(p, dict) and p.get("last_terminated_reason") == OOM_REASON
    )
    rollout_time = _parse_time(_get(pods, "deployment", "last_rollout_time"))
    revision = _int(_get(pods, "deployment", "revision"))

    if revision_at_start is not None:
        basis = "revision"
        rolled = revision is not None and revision != revision_at_start
        change = (
            f"revision at the injection snapshot {revision_at_start}: {'changed' if rolled else 'unchanged'}"
        )
    else:
        basis = "time"
        rolled = rollout_time is not None and rollout_time >= rollout_since
        side = "at or after" if rolled else "before"
        change = "no revision snapshot and no rollout time"
        if rollout_time is not None:
            change = (
                f"no revision snapshot; last rollout {rollout_time.isoformat()} "
                f"({side} {rollout_since.isoformat()})"
            )

    if "error" in metrics:
        metrics_ev = f"#{seq_metrics} get_service_metrics({service}) failed: {metrics['error']}"
    else:
        metrics_ev = (
            f"#{seq_metrics} {service} CPU of the hottest pod as a fraction of its limit (1-min averages): "
            f"minimum over the last ~2 min {_fmt(cpu_min)}, now {_fmt(cpu_now)}; memory as a fraction "
            f"of its limit now {_fmt(mem_now)}"
        )
    if "error" in pods:
        pods_ev = f"#{seq_pods} get_pod_status({service}) failed: {pods['error']}"
    else:
        pods_ev = (
            f"#{seq_pods} {service} Deployment revision {revision} ({change}); "
            f"pods last terminated with {OOM_REASON}: {', '.join(oom) if oom else 'none'}"
        )

    action: ActionName
    params = ActionParams()
    if rolled:
        rule, hypothesis, action = "rollout_in_incident", "bad_release", "rollback_deployment"
    elif oom or (mem_now is not None and mem_now >= MEM_THRESHOLD):
        rule = "oom_killed" if oom else "memory_high"
        hypothesis, action = ("oom" if oom else "memory_pressure"), "restart_pod"
    elif cpu_min is not None and cpu_min >= CPU_THRESHOLD:
        rule, hypothesis, action = "cpu_sustained", "cpu_saturation", "scale_up"
        params = ActionParams(delta=1)
    else:
        rule, hypothesis, action = "default", "network_delay", "restart_pod"

    decision = Decision(
        target=service,
        fault_hypothesis=hypothesis,
        action=action,
        params=params,
        evidence=[f"rule {RULES_VERSION}/{rule} on {service}", metrics_ev, pods_ev],
        confidence=1.0,
        abstain=False,
    )
    return decision, rule, basis


class RulesAgent:
    """Configuration (g); one instance per incident (the tool box is scoped to the incident)."""

    def __init__(
        self,
        toolbox: ToolProvider,
        policy_cfg: PolicyConfig,
        clock: Callable[[], float] = time.monotonic,
        *,
        rollout_lookback_s: int = ROLLOUT_LOOKBACK_S,
    ) -> None:
        self.toolbox = toolbox
        self.policy_cfg = policy_cfg
        self.clock = clock
        self.rollout_lookback_s = rollout_lookback_s

    def config(self) -> dict[str, Any]:
        """Parameters of the rule set, recorded in the trace (first transcript entry)."""
        return {
            "rules_version": RULES_VERSION,
            "cpu_threshold": CPU_THRESHOLD,
            "cpu_window_min": CPU_WINDOW_MIN,
            "mem_threshold": MEM_THRESHOLD,
            "rollout_lookback_s": self.rollout_lookback_s,
            "rollout_slack_s": ROLLOUT_SLACK_S,
            "k": self.policy_cfg.k,
        }

    def start(self, brief: IncidentBrief) -> RulesSession:
        session = RulesSession(self, brief)
        session.run_round(None)
        return session


class RulesSession:
    def __init__(self, agent: RulesAgent, brief: IncidentBrief, trace: AgentTrace | None = None) -> None:
        self._agent = agent
        self.brief = brief
        self.candidates: list[str] = [r.service for r in (brief.top_k or [])[: agent.policy_cfg.k]]
        self.rollout_since = brief.t_detect - timedelta(seconds=agent.rollout_lookback_s + ROLLOUT_SLACK_S)
        if trace is not None:
            self._restore(trace)
            return
        self._next = 0  # index of the next candidate
        self._round = 0
        self._trace = AgentTrace(
            provider=RULES_PROVIDER,
            model=RULES_VERSION,
            prompts_version=RULES_VERSION,  # no prompts: the rule set version
            temperature=None,
            max_tokens=0,
        )
        self._entry(
            "system",
            f"Deterministic rules {RULES_VERSION} (configuration g); no LLM.",
            config=agent.config(),
            rollout_since=self.rollout_since.isoformat(),
            revisions_at_start=brief.revisions_at_start,
        )

    @classmethod
    def from_trace(cls, agent: RulesAgent, brief: IncidentBrief, trace: AgentTrace) -> RulesSession:
        """Resume a session from its recorded trace (e.g. after a brain restart): the next round
        continues with the next untried candidate and the tool-call seqs continue."""
        return cls(agent, brief, trace)

    def _restore(self, trace: AgentTrace) -> None:
        if trace.provider != RULES_PROVIDER or trace.model != RULES_VERSION:
            raise ValueError(f"not a {RULES_VERSION} trace: {trace.provider}/{trace.model}")
        recorded = trace.transcript[0].get("config") if trace.transcript else None
        if recorded != self._agent.config():
            raise ValueError(f"rules config changed since the trace was recorded: {recorded}")
        self._trace = trace
        self._round = len(trace.decisions)
        # every round that reached a candidate recorded the fired rule
        self._next = sum(1 for e in trace.transcript if e["role"] == "assistant" and "rule" in e)

    @property
    def trace(self) -> AgentTrace:
        return self._trace

    @property
    def decision(self) -> Decision | None:
        return self._trace.decision

    def follow_up(self, feedback: Feedback) -> Decision:
        return self.run_round(feedback)

    def run_round(self, feedback: Feedback | None) -> Decision:
        self._round += 1
        clock = self._agent.clock
        t0 = clock()
        decision, reason = self._decide(feedback)
        trace = self._trace
        trace.decisions.append(decision)
        trace.abstain_reasons.append(reason)
        trace.decision = decision
        trace.abstain_reason = reason
        trace.latency_ms += round((clock() - t0) * 1000)
        return decision

    def _decide(self, feedback: Feedback | None) -> tuple[Decision, str | None]:
        rank = self._next + 1
        self._entry(
            "user",
            f"Apply {RULES_VERSION} to candidate rank {rank} of {len(self.candidates)}.",
            feedback=feedback.model_dump(mode="json") if feedback is not None else None,
        )
        if self.brief.top_k is None:
            return self._abstain("no localizer ranking: the rules need the top-1 candidate")
        if feedback is not None and feedback.actions_remaining <= 0:
            return self._abstain("no actions remain in this incident")
        if self._next >= len(self.candidates):
            return self._abstain(f"candidates exhausted: {len(self.candidates)} of top-k tried")
        service = self.candidates[self._next]
        self._next += 1
        seq_m, metrics = self._tool("get_service_metrics", {"service": service, "window_min": CPU_WINDOW_MIN})
        seq_p, pods = self._tool("get_pod_status", {"service": service})
        snapshot = self.brief.revisions_at_start
        decision, rule, basis = decide(
            service,
            metrics,
            pods,
            revision_at_start=None if snapshot is None else snapshot.get(service),
            rollout_since=self.rollout_since,
            seq_metrics=seq_m,
            seq_pods=seq_p,
        )
        self._entry(
            "assistant",
            json.dumps(decision.model_dump(mode="json")),
            rule=rule,
            rollout_basis=basis,
            rank=rank,
        )
        return decision, None

    def _abstain(self, reason: str) -> tuple[Decision, str]:
        decision = Decision(abstain=True)
        self._entry("assistant", json.dumps(decision.model_dump(mode="json")), abstain_reason=reason)
        return decision, reason

    def _tool(self, name: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        agent = self._agent
        seq = len(self._trace.tool_calls) + 1
        start = agent.clock()
        result = safe_tool_call(agent.toolbox, name, args)
        latency_ms = round((agent.clock() - start) * 1000)
        self._trace.tool_calls.append(
            ToolCall(
                seq=seq,
                tool=name,
                args=args,
                result_digest=result.digest,
                result_bytes=result.bytes,
                latency_ms=latency_ms,
                error=result.error,
            )
        )
        data: dict[str, Any] = json.loads(result.text)
        payload = {"seq": seq, "tool": name, "result": data}
        content = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        self._entry("tool", content, seq=seq, tool=name, is_error=result.error is not None)
        if result.error is not None:
            data = {"error": result.error}
        return seq, data

    def _entry(self, role: Role, content: str, **extra: Any) -> None:
        trace = self._trace
        index = len(trace.transcript)
        trace.transcript.append({"role": role, "content": content, "round": self._round, **extra})
        trace.turns.append(
            LLMTurn(
                seq=len(trace.turns) + 1,
                role=role,
                content_ref=f"transcript[{index}]",
            )
        )


__all__ = [
    "CPU_THRESHOLD",
    "MEM_THRESHOLD",
    "ROLLOUT_LOOKBACK_S",
    "RULES_VERSION",
    "RulesAgent",
    "RulesSession",
    "decide",
]
