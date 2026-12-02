"""Versioned prompts of the LLM agent (docs/ARCHITECTURE.md §7.2) and their rendering.

The templates are package data (`system_<v>.md`, `verify_<v>.md`, `feedback_<v>.md` next to this
module, shipped in the wheel) loaded with `importlib.resources`; placeholders are
`string.Template` `$names`, substituted strictly (a missing value raises, so no placeholder can
leak into a prompt). The rendered text is what the model sees and what `AgentTrace.transcript`
records; `PROMPTS_VERSION` goes into `AgentTrace.prompts_version` and `Prompts.digest()` can be put
into the run's `config_snapshot`.

Versions: `prompts-v1` (records before ADR-025: verification = M checks that must all pass),
`prompts-v2` (ADR-025: the series rule — `checks` consecutive healthy measurements within
`verify_window_seconds` after T_wait — and the absolute p99 floor; only `system` differs, `verify`
and `feedback` are copies of v1) and `prompts-v3` (current, ADR-026: `system` adds the re-check
after a rollback and "there is no submit tool"; `verify` and `feedback` are copies of v2; the
feedback always reports the latest SLO measurement — `Feedback.slo_latest`, and the re-check series
`Feedback.recheck` — instead of the fixed "The incident is not resolved", see `render_feedback`).
Old files and messages stay untouched so old records keep their digest and render as before.

- `system_v3`: role, task, the four actions with semantics and undo, the verification protocol,
  the policy P1-P5 in plain words (the Allowed table, k, N_max, max_replicas etc. are rendered from
  `PolicyConfig`), the untrusted-data rule, cost discipline. Rendered once per agent and identical
  on every call of every incident with the same configuration and limits.
- `verify_v3`: the incident brief (`IncidentBrief`), first user message of an incident.
- `feedback_v3`: the outcome of the previous decision (`Feedback`), the user message that starts a
  follow-up decision round.
- `FINAL_TURN_V1` / `FINAL_TURN_FORCED_V1`: the short user message that precedes the forced
  structured decision turn; `FEEDBACK_CLOSING_V1` / `FEEDBACK_NO_ACTIONS_V1` close the feedback;
  `DECISION_LOST_V1` opens a feedback after a round whose decision was not received (versioned
  here with the templates, part of `Prompts.digest()`).

Text that originates outside our code (a rejected target name, the policy detail quoting it, an
actuator/Kubernetes rollback error) is capped and JSON-quoted in the feedback, never spliced raw.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from string import Template
from typing import Any

from rcagent_core.agent.brief import Feedback, IncidentBrief
from rcagent_core.policy import HYPOTHESIS_TO_FAULT, PolicyConfig
from rcagent_core.schemas import SloCheck, regressed

PROMPTS_VERSION = "prompts-v3"

SLO_SERVICE = "frontend"

FINAL_TURN_V1 = "Submit your decision now."
FEEDBACK_CLOSING_V1 = (
    "The incident is not resolved. Earlier tool results stay citable by their `#<seq>`, and you may "
    "investigate further with the tool calls you have left. Do not repeat the action that just failed "
    "on the same target; choose a different target or action only if the evidence supports it, "
    "otherwise abstain. Then reply without a tool call to submit the next decision."
)
FEEDBACK_NO_ACTIONS_V1 = (
    "No actions remain in this incident: reply without a tool call and abstain in the decision."
)
# prompts-v3 (ADR-026): the state of the incident is derived from the latest measurement in the
# outcome text, and the closing no longer says "to submit" (models invented submit tools).
FEEDBACK_CLOSING_V3 = (
    "Earlier tool results stay citable by their `#<seq>`, and you may investigate further with the tool "
    "calls you have left. Do not repeat the action that just failed on the same target; choose a different "
    "target or action only if the evidence supports it, otherwise abstain. When you are done, reply with "
    "text only, without a tool call; you will then be asked for the next decision."
)
DECISION_LOST_V1 = "Your previous decision was not received ($reason); nothing was executed."
UNTRUSTED_CAP = 300  # characters of external text quoted in the feedback
FINAL_TURN_FORCED_V1 = (
    "Investigation stopped: $reason. No more tool calls are possible. "
    "Submit your decision now, based on the tool results gathered so far."
)

# Plain-language meaning of each hypothesis label (P2), shown next to the Allowed table.
HYPOTHESIS_HINTS: dict[str, str] = {
    "cpu_saturation": "CPU of the service's containers at or near the limit",
    "memory_pressure": "memory of the service's containers near the limit",
    "oom": "containers of the service are OOMKilled and restarted",
    "network_delay": "added network latency on the service's traffic: calls to it are slow while its "
    "CPU, memory and pods look normal",
    "bad_release": "a recent rollout (new revision or image) broke the service",
    "misconfiguration": "a recent change of the Deployment's configuration broke the service",
}

TRIGGER_TEXT: dict[str, str] = {
    "bocpd_and_slo": "change point in the service metrics and SLO breach of frontend",
    "bocpd_only": "change point in the service metrics",
    "slo_only": "SLO breach of frontend",
    "timeout": "no detector signal within the observation window",
}


@dataclass(frozen=True)
class Prompts:
    version: str
    system: str
    verify: str
    feedback: str
    final_turn: str
    final_turn_forced: str
    feedback_closing: str
    feedback_no_actions: str
    decision_lost: str

    def digest(self) -> str:
        """sha256 (first 12 hex chars) over all templates: identifies the exact prompt text."""
        blob = json.dumps(
            [
                self.version,
                self.system,
                self.verify,
                self.feedback,
                self.final_turn,
                self.final_turn_forced,
                self.feedback_closing,
                self.feedback_no_actions,
                self.decision_lost,
            ]
        )
        return hashlib.sha256(blob.encode()).hexdigest()[:12]


_V1_MESSAGES = (
    FINAL_TURN_V1,
    FINAL_TURN_FORCED_V1,
    FEEDBACK_CLOSING_V1,
    FEEDBACK_NO_ACTIONS_V1,
    DECISION_LOST_V1,
)
_V3_MESSAGES = (
    FINAL_TURN_V1,
    FINAL_TURN_FORCED_V1,
    FEEDBACK_CLOSING_V3,
    FEEDBACK_NO_ACTIONS_V1,
    DECISION_LOST_V1,
)
_FINAL: dict[str, tuple[str, str, str, str, str]] = {
    "v1": _V1_MESSAGES,
    "v2": _V1_MESSAGES,
    "v3": _V3_MESSAGES,
}
# Versions whose feedback reports the latest SLO measurement (ADR-026); v1/v2 render as recorded.
_REPORTS_LATEST = frozenset({"prompts-v3"})


def load_prompts(version: str = PROMPTS_VERSION) -> Prompts:
    """Load the templates of `version` ("prompts-v1" … "prompts-v3") from the package data."""
    suffix = version.removeprefix("prompts-")
    if suffix not in _FINAL:
        raise ValueError(f"unknown prompts version {version!r}; known: {[f'prompts-{v}' for v in _FINAL]}")
    root = resources.files(__name__)

    def read(name: str) -> str:
        return root.joinpath(f"{name}_{suffix}.md").read_text(encoding="utf-8")

    final, forced, closing, no_actions, lost = _FINAL[suffix]
    return Prompts(
        version=version,
        system=read("system"),
        verify=read("verify"),
        feedback=read("feedback"),
        final_turn=final,
        final_turn_forced=forced,
        feedback_closing=closing,
        feedback_no_actions=no_actions,
        decision_lost=lost,
    )


# ---------------------------------------------------------------------------- formatting helpers


def _num(value: float | None, digits: int = 1) -> str:
    return "no data" if value is None else f"{value:.{digits}f}"


def _pct(value: float | None) -> str:
    return "no data" if value is None else f"{value * 100:.2f} %"


def _time(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def _names(items: list[str] | set[str]) -> str:
    return ", ".join(sorted(items)) if items else "none"


def quote(text: str, cap: int = UNTRUSTED_CAP) -> str:
    """External text for a prompt: capped and JSON-quoted (escapes newlines and quotes)."""
    return json.dumps(text if len(text) <= cap else text[: cap - 1] + "…", ensure_ascii=False)


def undo_list(cfg: PolicyConfig) -> str:
    """P3 operators from `cfg.undo`, e.g. "`restart_pod`: none (idempotent, accepted), ..."."""
    parts = []
    for action, op in cfg.undo.items():
        note = " (idempotent, accepted only for `restart_pod`)" if op == "none" else ""
        parts.append(f"`{action}`: {op}{note}")
    return "; ".join(parts)


def allowed_table(cfg: PolicyConfig) -> str:
    """Markdown table: hypothesis label → fault type → allowed actions (P2), from `cfg.allowed`."""
    rows = ["| Hypothesis label | Meaning | Allowed actions |", "|---|---|---|"]
    for label, fault in HYPOTHESIS_TO_FAULT.items():
        actions = ", ".join(f"`{a}`" for a in cfg.allowed.get(fault, [])) or "none"
        rows.append(f"| `{label}` | {HYPOTHESIS_HINTS[label]} | {actions} |")
    return "\n".join(rows)


def slo_lines(check: SloCheck, baseline_p99_ms: dict[str, float], cfg: PolicyConfig) -> list[str]:
    """SLO state of one measurement as bullet lines (frontend first, then unhealthy services)."""
    base = baseline_p99_ms.get(SLO_SERVICE)
    bound = f"; healthy at most {cfg.p99_bound(base):.1f} ms" if base is not None else ""
    lines = [
        f"- {SLO_SERVICE} p99 latency: {_num(check.p99_ms.get(SLO_SERVICE))} ms "
        f"(baseline {_num(base)} ms{bound})",
        f"- {SLO_SERVICE} error rate: {_pct(check.error_rate.get(SLO_SERVICE))} "
        f"(healthy below {cfg.error_rate * 100:.2f} %)",
    ]
    if check.unhealthy:
        parts = []
        for svc in sorted(check.unhealthy):
            b = baseline_p99_ms.get(svc)
            parts.append(
                f"{svc} (p99 {_num(check.p99_ms.get(svc))} ms vs baseline {_num(b)} ms, "
                f"errors {_pct(check.error_rate.get(svc))})"
            )
        lines.append(f"- unhealthy services: {'; '.join(parts)}")
    else:
        lines.append("- unhealthy services: none")
    lines.append(f"- services without data: {_names(check.no_data)}")
    if check.shed_rate_429 is not None:
        lines.append(f"- requests rejected with HTTP 429 by the edge proxy: {_pct(check.shed_rate_429)}")
    return lines


# ---------------------------------------------------------------------------- rendering


def render_system(prompts: Prompts, cfg: PolicyConfig, max_tool_calls: int) -> str:
    return Template(prompts.system).substitute(
        max_replicas=cfg.max_replicas,
        traffic_limit_rps=cfg.traffic_limit_rps,
        t_wait_seconds=cfg.t_wait_seconds,
        checks=cfg.checks,
        check_interval_seconds=cfg.check_interval_seconds,
        verify_window_seconds=cfg.verify_window,
        p99_factor=f"{cfg.p99_factor:g}",
        p99_floor_ms=f"{cfg.p99_floor_ms:g}",
        error_rate_pct=f"{cfg.error_rate * 100:g}",
        k=cfg.k,
        allowed_table=allowed_table(cfg),
        undo_list=undo_list(cfg),
        n_max=cfg.n_max,
        min_evidence=cfg.min_evidence,
        max_tool_calls=max_tool_calls,
    )


def render_verify(prompts: Prompts, brief: IncidentBrief, cfg: PolicyConfig) -> str:
    if brief.top_k is None:
        window_line = f"The incident window starts at {_time(brief.window_from)}."
        candidates = (
            "No localizer ranking is available in this configuration. Every application service is a "
            f"candidate: {_names(brief.scope)}."
        )
    else:
        window_line = f"The localizer analysed the metrics from {_time(brief.window_from)} onwards."
        top = brief.top_k[: cfg.k]
        rows = [f"The localizer ranked these top-{cfg.k} candidates (higher score = more anomalous):"]
        for i, r in enumerate(top, start=1):
            metric = f"; most anomalous metric: {r.best_metric}" if r.best_metric else ""
            rows.append(f"{i}. {r.service}: score {r.score:.3f}{metric}")
        candidates = "\n".join(rows) if top else "The localizer returned no candidates."
    if brief.neighbours:
        neighbours = "\n".join(
            f"- {svc}: {_names(set(nbrs))}" for svc, nbrs in sorted(brief.neighbours.items())
        )
    else:
        neighbours = "Not provided; use get_dependency_graph if you need them."
    return Template(prompts.verify).substitute(
        incident_id=brief.incident_id,
        t_detect=_time(brief.t_detect),
        trigger=TRIGGER_TEXT.get(brief.trigger, brief.trigger),
        window_line=window_line,
        slo_t=_time(brief.slo_before.t),
        slo_state="\n".join(slo_lines(brief.slo_before, brief.baseline_p99_ms, cfg)),
        candidates=candidates,
        scope=_names(brief.scope),
        neighbours=neighbours,
        actions_done=brief.actions_done,
        n_max=cfg.n_max,
        min_evidence=cfg.min_evidence,
    )


def _check_line(i: int, check: SloCheck, mark_series: bool = False) -> str:
    """`mark_series`: suffix the checks of the judged series (only when some check is not in it, so
    records before ADR-025, where every check is judged, render as before)."""
    judged = " (judged series)" if mark_series and check.series else ""
    return (
        f"- check {i} at {_time(check.t)}: {SLO_SERVICE} p99 {_num(check.p99_ms.get(SLO_SERVICE))} ms, "
        f"{SLO_SERVICE} errors {_pct(check.error_rate.get(SLO_SERVICE))}, "
        f"unhealthy: {_names(check.unhealthy)}, passed: {'yes' if check.passed else 'no'}{judged}"
    )


def _params(params: dict[str, Any]) -> str:
    shown = {k: v for k, v in params.items() if v is not None}
    return json.dumps(shown, sort_keys=True) if shown else "defaults"


def render_feedback(
    prompts: Prompts,
    feedback: Feedback,
    cfg: PolicyConfig,
    decision_no: int,
    baseline_p99_ms: dict[str, float],
    *,
    decision_lost: str | None = None,
) -> str:
    """`decision_lost`: why the previous round produced no decision (loop failure), or None."""
    parts: list[str] = []
    if decision_lost is not None:
        parts.append(Template(prompts.decision_lost).substitute(reason=quote(decision_lost)))
    pc = feedback.policy_check
    if pc is not None and not pc.passed:
        rules = ", ".join(pc.failed_rules) or "none"
        what = f"`{feedback.action}` on {quote(feedback.target)}" if feedback.action else "Your decision"
        parts.append(
            f"{what} was refused by the policy before execution; nothing was changed in the cluster.\n"
            f"Failed rules: {rules}. Detail: {quote(pc.detail)}"
        )
    elif feedback.action is not None:
        state = feedback.state or "unknown"
        parts.append(
            f"Action executed: `{feedback.action}` on {quote(feedback.target)} with params "
            f"{_params(feedback.params)}; final state: {state}."
        )
    else:
        parts.append(f"No action was executed (state: {feedback.state or 'unknown'}).")

    if feedback.slo_before is not None:
        parts.append(
            f"SLO right before the action (at {_time(feedback.slo_before.t)}):\n"
            + "\n".join(slo_lines(feedback.slo_before, baseline_p99_ms, cfg))
        )
    if feedback.verify_checks:
        mark = not all(c.series for c in feedback.verify_checks)
        lines = [_check_line(i, c, mark) for i, c in enumerate(feedback.verify_checks, start=1)]
        parts.append("SLO verification after the action (failed):\n" + "\n".join(lines))
        if feedback.slo_before is not None:
            collateral: set[str] = set()
            for c in feedback.verify_checks:
                if c.series:  # judged on the series only (ADR-025), not on the transient tail
                    collateral |= set(regressed(feedback.slo_before, c))
            parts.append(f"Services healthy before the action and unhealthy after it: {_names(collateral)}.")
    rb = feedback.rollback
    if rb is not None:
        slo_restored = {True: "yes", False: "no", None: "not measured"}[rb.slo_restored]
        error = f"; error: {quote(rb.error)}" if rb.error else ""
        parts.append(
            f"Rollback of the action: cluster state restored: {'yes' if rb.restored else 'no'}; "
            f"SLO back to the pre-action level: {slo_restored}{error}."
        )
    elif feedback.verify_checks:
        parts.append("No rollback was performed (the action has no undo).")
    if prompts.version in _REPORTS_LATEST:
        parts.extend(_latest_parts(feedback, cfg, baseline_p99_ms))

    return Template(prompts.feedback).substitute(
        decision_no=decision_no,
        outcome="\n\n".join(parts),
        actions_remaining=feedback.actions_remaining,
        n_max=cfg.n_max,
        closing=prompts.feedback_closing if feedback.actions_remaining > 0 else prompts.feedback_no_actions,
    )


def _latest_parts(feedback: Feedback, cfg: PolicyConfig, baseline_p99_ms: dict[str, float]) -> list[str]:
    """prompts-v3 (ADR-026): the re-check series, if one ran, and the state of the incident derived
    from the latest measurement (instead of the fixed "The incident is not resolved")."""
    parts: list[str] = []
    if feedback.recheck:
        lines = [_check_line(i, c, True) for i, c in enumerate(feedback.recheck, start=1)]
        when = "after the rollback" if feedback.rollback is not None else "after the failed verification"
        parts.append(
            f"The SLO measurement {when} was healthy, so the SLO was checked again WITHOUT a "
            f"new action, with the same rule ({cfg.checks} consecutive healthy measurements). That series "
            "was not confirmed:\n" + "\n".join(lines)
        )
    latest = feedback.slo_latest
    if latest is None:
        parts.append("No newer SLO measurement is available. The incident is not resolved.")
        return parts
    state = "healthy" if latest.passed else "violated"
    parts.append(
        f"The latest SLO measurement, at {_time(latest.t)}, shows the SLO is {state}:\n"
        + "\n".join(slo_lines(latest, baseline_p99_ms, cfg))
    )
    if latest.passed:
        worse = regressed(feedback.slo_before, latest) if feedback.slo_before is not None else []
        if feedback.recheck:
            verdict = (
                "This latest measurement is healthy, but the re-check series without a new action did not "
                f"reach {cfg.checks} consecutive healthy measurements, so the recovery is not confirmed and "
                "the incident is not resolved."
            )
        else:
            verdict = "The SLO of frontend is met in this measurement, but the incident is not resolved"
            verdict += (
                f": services healthy before the action are unhealthy now: {_names(worse)}." if worse else "."
            )
        parts.append(verdict)
    else:
        parts.append("The incident is not resolved.")
    return parts


def render_final_turn(prompts: Prompts, forced_reason: str | None) -> str:
    if forced_reason is None:
        return prompts.final_turn
    return Template(prompts.final_turn_forced).substitute(reason=forced_reason)


__all__ = [
    "HYPOTHESIS_HINTS",
    "PROMPTS_VERSION",
    "Prompts",
    "allowed_table",
    "load_prompts",
    "quote",
    "render_feedback",
    "render_final_turn",
    "render_system",
    "render_verify",
    "slo_lines",
    "undo_list",
]
