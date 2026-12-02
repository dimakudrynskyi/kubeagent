"""The LLM agent loop (docs/ARCHITECTURE.md §5 step 4, §7): verify the candidates with read-only
tools, then submit ONE structured `Decision`, possibly over several decision rounds per incident.

Usage (one incident)::

    agent = Agent(adapter, toolbox, policy_cfg, AgentLimits(), budget=budget)
    session = agent.start(brief)            # round 1: brief → investigation → Decision
    session.decision                        # the last Decision (abstain=True when abstaining)
    session.follow_up(feedback)             # round 2..: feedback → investigation → next Decision
    session.trace                           # AgentTrace with everything, for the run record

Resume: `AgentSession.from_trace(agent, brief, trace)` rebuilds the session from a recorded (e.g.
JSON-stored) trace after a brain restart; `follow_up` then sends exactly what the uninterrupted
session would have sent (`RulesSession.from_trace` likewise for configuration (g)).

One round: send the conversation with the tool specs (`output_schema=None`); while the model asks
for tools, execute them and append the results; when it answers without tool calls, append the
short "Submit your decision now." user message and make the final call with
`output_schema=decision_output_schema()`. The structured reply is validated with `Decision`.
Feedback rounds continue the SAME conversation, so the model keeps its earlier tool results
(still citable by `#<seq>`) and, for providers with thinking, its signed reasoning.

Conversation invariants (required by providers that replay signed thinking blocks, see
`llm.base.Message`):

- the history is append-only: earlier messages are never edited, removed or reordered; the system
  prompt and the tools list are byte-identical on every call of the session, the final structured
  turn included (`tools` is passed there too);
- every assistant message carries the reply's `provider_state` and its tool calls (`tool_uses`);
- every tool call of an appended reply gets exactly one tool result, all results of one reply in
  one batch in call order, directly after the reply (`is_error=True` for failed, refused or
  over-limit calls); user messages only ever follow a complete batch;
- a reply with `stop_reason` `max_tokens` or `refusal` in the investigation phase is NOT appended
  and its tool calls are NOT executed (a truncated turn may hold unsigned/partial blocks); it is
  kept in the transcript with `discarded: true`. `refusal` → abstain; `max_tokens` → final turn.

Tool results sent to the model: compact JSON `{"seq": <global tool-call seq>, "tool": <name>,
"result": <ToolResult.text parsed>}`. `seq` is 1-based over the whole incident (all rounds), equals
`ToolCall.seq` and is what evidence cites as `#<seq>`; calls refused by the tool-call cap get
`"seq": null` and no `ToolCall` (they were never executed). `ToolCall.result_digest/result_bytes`
are those of `ToolResult.text`. The system prompt states that tool results are untrusted data.

A non-forced reply that already carries `structured` (only the scripted `FakeAdapter`, e.g.
`llm.default_script`, does this; real adapters return `structured` only when `output_schema` is
given) is taken as the round's final answer without an extra call.

Final turn failures. `StructuredOutputError` (the adapter's reply is recorded with its usage and
charged) or a reply that does not validate as `Decision` → the identical final request is retried
ONCE (`AgentLimits.final_turn_retries`, only if the budget reserve succeeds and the round's time
limit is not exceeded). The failed reply stays in the transcript (`discarded: true`) but is not
appended to the history, so the retry re-sends exactly the same messages. If the retry fails too →
abstain with `abstain_reason` "no structured decision: ..." / "invalid decision: ...".
`LLMUnavailable` (e.g. the Ollama placeholder), `LLMError` (after the adapter's own retries) or any
other adapter exception → abstain immediately, the failed call recorded with `failed: true`.

Limits (`AgentLimits`, `limits_hit` codes in parentheses); reaching one stops the investigation and
forces the final structured turn (the forced-turn message names the reason), so the agent still
decides on the evidence gathered so far instead of escalating:

- `max_tool_calls` = 12 per incident (all rounds together; ARCHITECTURE §7.1 "per incident")
  ("tool_calls"); calls beyond the cap within one reply get the error result "tool-call limit
  reached" and are not executed;
- `max_total_tokens` = 120 000 per incident ("tokens"): before an investigation call, the
  cumulative tokens (in + out) of the session plus the estimated input of the next call plus
  `EST_OUTPUT_TOKENS` must stay within the cap. "In" counts every input token of a call - uncached,
  cache writes and cache reads alike - so prompt caching changes the price of a call, not when the
  token limit is reached. The final structured turn is always attempted
  (its cost is bounded by the budget);
- `total_timeout_s` = 240 s per decision round, a SOFT limit (ARCHITECTURE §7.1: total timeout
  of step 4) ("timeout"): it is checked between calls, so a round can exceed it by the duration of
  the call in flight plus the final turn; each LLM call is bounded by the adapters' 120 s timeout;
- budget ("budget"): see below.

Deviations from the Stage 3 plan / ARCHITECTURE §7.1 (ADR material, the ADR itself in Task 19):

1. Token limit 120 000 cumulative tokens (in + out, all calls of the incident) instead of 30 000.
   Every call re-sends the whole history (system prompt + tool specs ≈ 3-4 k tokens, plus every
   tool result so far, plus thinking), so 30 000 cumulative tokens would stop the agent after
   about four calls, before it can verify two evidence families for more than one candidate.
   At Claude's prices 120 000 tokens cost about $0.32 (e.g. 110 k in x $2/M = $0.22 plus
   10 k out x $10/M = $0.10), the same order as the per-incident budget cap of $0.25 (ADR-003),
   which is the binding cost limit. With prompt caching (ADR-022) the same tokens cost less; the
   token limit still counts every input token, cached or not.
2. Reaching a limit forces a final decision on the evidence so far instead of escalating; the
   decision still has to pass the policy (P5 refuses it if the evidence is insufficient), so a
   limit never lets an unverified action through, and the record shows `limits_hit`.
3. The 240 s step-4 timeout is per decision round and soft (see above); the plan's 120 s per LLM
   response is the adapters' per-call timeout.

Budget (`llm.Budget`, optional; None = unlimited, used in tests). Before every LLM call
`budget.reserve(incident_id, estimate)`. `est_tokens_in` = all input tokens of the last reply
appended to the history (uncached + cache writes + cache reads) + its tokens_out (it is re-sent)
plus `len(text) / CHARS_PER_TOKEN` of the messages appended since; for the first call of the session
the system prompt and the tool specs are estimated the same way. Without explicit prompt caching
(`LLMConfig.explicit_cache` false) `estimate = (est_tokens_in x price_in + EST_OUTPUT_TOKENS x
price_out) / 1e6`. With it (ADR-022) the estimate uses the same prices as the charge
(`llm.base.cost_usd`) and is an upper bound for the input: the prompt the previous call of the same
round sent (an investigation call; it wrote the cache moments ago) at the cache-read price, the
rest at the messages cache-write price; when there is no such call (first call of a round, the
final structured turn, whose format change invalidates the system and messages caches) the system
prompt + tool specs at the highest input price (a cold 1-hour write) and the rest at the messages
write price. After the call `budget.charge(incident_id, actual - estimate)` settles the
reservation (also for
`StructuredOutputError` replies, which were billed); a failed call releases it
(`charge(-estimate)`); the reservation is settled in `try/finally`, so an exception never leaves
it booked. Before an investigation call the loop also checks that the incident's spend plus the
estimate of this call plus the estimate of a following final turn (`est_tokens_in +
EST_OUTPUT_TOKENS` input) stays within the incident, daily and total caps; otherwise it stops
investigating ("budget") and goes straight to the final turn, so the remaining budget is used to
decide rather than to abstain. If a reserve is refused anyway → `limits_hit` "budget" and the
final turn is attempted (its own reserve); if that is refused too → abstain with the reason
"budget (incident cap): ...", "budget (daily cap): ..." or "budget (total cap): ..."
(`BudgetVerdict.cap`): the orchestrator ends the incident with escalation "budget" - status
`completed` for the per-incident cap (a limit of the method), `aborted` for the daily and total
caps (halt the matrix).

Robustness: a tool box exception becomes an error tool result (the model sees it, `ToolCall.error`
is set); any unexpected exception inside a round closes the pending tool calls with error results
and abstains with "agent error: ...", so the trace and the history stay valid.
`ToolCall` is recorded before its tool message is appended: after a crash between the two, the
resumed session answers the call with "not executed" and the seq is never reused for another
result (the model never saw that seq). Duplicate tool-use ids in a reply are logged (each call is
still answered).

Record (`AgentTrace`). `transcript` holds every message once, in order, as JSON-serialisable dicts
with the keys of `llm.base.Message` (`role`, `content`, `tool_uses`, `tool_use_id`, `is_error`,
`provider_state`) plus `round` (1-based decision round). Extra keys: system entry (one per session):
`tools` (the specs as sent), `output_schema`, `prompts_digest`; assistant entries: `tokens_in`,
`tokens_out`, `tokens_cache_write`, `tokens_cache_write_1h`, `tokens_cache_read`, `latency_ms`
(provider-measured), `stop_reason`, `raw`, `structured`, `cost_usd`,
`forced` (output_schema given), `discarded` (true = not part of the conversation history),
`error`; failed calls (no reply): role "assistant", `failed: true`, `error`, `latency_ms`
(wall clock); tool entries: `seq`, `tool`. Filtering out `discarded`/`failed` entries and the
system entry yields exactly the message list sent to the model. `turns` has one `LLMTurn` per
transcript entry (`content_ref` = "transcript[<i>]"). `tokens_*`/`cost_usd` sum all calls
(`tokens_in` uncached input, `tokens_cache_write`/`tokens_cache_read` the cached part),
discarded ones included; `latency_ms` is the wall-clock time spent in the rounds (LLM + tools).
`decisions`/`abstain_reasons` have one item per round; an abstaining model gets the reason
"model abstained". A follow-up after a round whose decision was not received (loop failure)
starts with "Your previous decision was not received (<reason>)".
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from rcagent_core.agent.brief import Feedback, IncidentBrief
from rcagent_core.agent.prompts import (
    Prompts,
    load_prompts,
    render_feedback,
    render_final_turn,
    render_system,
    render_verify,
)
from rcagent_core.agent.tools import ToolResult, canonical_json, digest_of, mask_secrets
from rcagent_core.llm.base import (
    LLMAdapter,
    LLMError,
    LLMReply,
    LLMUnavailable,
    Message,
    StructuredOutputError,
    ToolSpec,
    ToolUse,
    reply_cost_usd,
)
from rcagent_core.llm.budget import Budget
from rcagent_core.logging import get_logger
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import AgentTrace, Decision, LLMTurn, ToolCall, decision_output_schema

log = get_logger(__name__)

EST_OUTPUT_TOKENS = 1000  # assumed output tokens of one call, for the budget reserve and token cap
CHARS_PER_TOKEN = 4  # rough size of a token in characters, for estimates only
TRUNCATED_STOPS: frozenset[str] = frozenset({"max_tokens", "refusal"})
TOOL_LIMIT_ERROR = "tool-call limit reached: this call was not executed; submit your decision"
NO_TOOLS_IN_FINAL_TURN = "tool calls are not available in the decision turn; this call was not executed"
RESUMED_NOT_EXECUTED = "not executed: the agent was restarted before this call ran"
AGENT_ERROR_NOT_EXECUTED = "not executed: the agent failed before this call ran"
MODEL_ABSTAINED = "model abstained"
_MAX_REASON_CHARS = 500

Role = Literal["system", "user", "assistant", "tool"]


class AgentLimits(BaseModel):
    """Limits of the agent (see the module docstring for units and scope)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_tool_calls: int = 12  # per incident
    max_total_tokens: int = 120_000  # per incident, tokens in + out of all calls
    total_timeout_s: float = 240.0  # per decision round, wall clock
    final_turn_retries: int = 1  # extra attempts of the final structured turn


class ToolProvider(Protocol):
    """What the loop needs from `agent.tools.ToolBox`."""

    def specs(self) -> list[ToolSpec]: ...

    def call(self, name: str, args: Mapping[str, Any] | None) -> ToolResult: ...


class _Abstain(Exception):  # noqa: N818 - internal control flow, not an error
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason[:_MAX_REASON_CHARS]


class _BudgetDenied(Exception):  # noqa: N818
    def __init__(self, cap: str | None) -> None:
        super().__init__(cap)
        self.cap = cap or "incident"


class _NoStructured(Exception):  # noqa: N818
    pass


def error_result(message: str) -> ToolResult:
    """A tool result for a failure outside the tool box's own error handling (masked, capped)."""
    message = mask_secrets(message)[:_MAX_REASON_CHARS]
    text = canonical_json({"error": message})
    return ToolResult(
        data={"error": message}, text=text, digest=digest_of(text), bytes=len(text.encode()), error=message
    )


def safe_tool_call(toolbox: ToolProvider, name: str, args: Mapping[str, Any] | None) -> ToolResult:
    """`toolbox.call`, with any exception turned into an error result (`ToolBox` never raises; a
    custom provider might)."""
    try:
        return toolbox.call(name, args)
    except Exception as exc:
        log.warning("agent_tool_raised", tool=name, error=str(exc))
        return error_result(f"tool failure in {name}: {type(exc).__name__}: {exc}")


def _compact(data: Any) -> str:
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def _entry_tokens_in(entry: Mapping[str, Any]) -> int:
    """All input tokens of a recorded call (records without cache fields: `tokens_in` is all)."""
    return sum(int(entry.get(k) or 0) for k in ("tokens_in", "tokens_cache_write", "tokens_cache_read"))


def _short(text: str) -> str:
    return text if len(text) <= _MAX_REASON_CHARS else text[: _MAX_REASON_CHARS - 1] + "…"


class Agent:
    """LLM agent of configurations (b), (v) and the full method; one instance per incident (the
    tool box is scoped to the incident). The system prompt is rendered once here."""

    def __init__(
        self,
        adapter: LLMAdapter,
        toolbox: ToolProvider,
        policy_cfg: PolicyConfig,
        limits: AgentLimits | None = None,
        *,
        budget: Budget | None = None,
        clock: Callable[[], float] = time.monotonic,
        prompts: Prompts | None = None,
    ) -> None:
        self.adapter = adapter
        self.toolbox = toolbox
        self.policy_cfg = policy_cfg
        self.limits = limits if limits is not None else AgentLimits()
        self.budget = budget
        self.clock = clock
        self.prompts = prompts if prompts is not None else load_prompts()
        self.system = render_system(self.prompts, policy_cfg, self.limits.max_tool_calls)

    def start(self, brief: IncidentBrief) -> AgentSession:
        """Open the incident's conversation and run the first decision round."""
        session = AgentSession(self, brief)
        session.run_round(render_verify(self.prompts, brief, self.policy_cfg))
        return session


def _llm_setup(agent: Agent) -> dict[str, Any]:
    """The request-shaping LLM settings a resumed session must reproduce."""
    cfg = agent.adapter.config
    return cfg.model_dump(mode="json", include={"provider", "model", "temperature", "max_tokens", "options"})


class AgentSession:
    """The conversation of one incident; see the module docstring."""

    def __init__(self, agent: Agent, brief: IncidentBrief, trace: AgentTrace | None = None) -> None:
        self._agent = agent
        self.brief = brief
        self.messages: list[Message] = []
        self.tools: list[ToolSpec] = agent.toolbox.specs()
        self._schema = decision_output_schema()
        self._round = 0
        self._est_base: int | None = None  # estimated tokens of the history already sent
        self._sent_upto = 0  # messages covered by `_est_base`
        # (round, input tokens) of the last investigation call: its prompt is in the prompt cache
        self._warm: tuple[int, int] | None = None
        if trace is not None:
            self._restore(trace)
            return
        cfg = agent.adapter.config
        self._trace = AgentTrace(
            provider=cfg.provider,
            model=cfg.model,
            prompts_version=agent.prompts.version,
            temperature=cfg.temperature,
            max_tokens=cfg.max_tokens,
        )
        self._entry(
            "system",
            agent.system,
            tools=[t.model_dump(mode="json") for t in self.tools],
            output_schema=self._schema,
            prompts_digest=agent.prompts.digest(),
            llm=_llm_setup(agent),
        )

    @classmethod
    def from_trace(cls, agent: Agent, brief: IncidentBrief, trace: AgentTrace) -> AgentSession:
        """Resume an incident's conversation from its recorded trace (e.g. after a brain restart
        while awaiting approval), so `follow_up` continues it exactly as the original session would.

        The message history is rebuilt from `trace.transcript`: the system entry and the entries
        marked `discarded` or `failed` are dropped; `tool_uses`, `tool_use_id`, `is_error` and
        `provider_state` are restored. The trace object itself is continued (appended to). The
        agent must reproduce the recorded conversation setup: same provider and model, a
        byte-identical system prompt and identical tool specs, else `ValueError` (replaying
        signed thinking to another model or under another prompt is not allowed); the prompts
        version and digest and the LLM settings (temperature, max_tokens, options) are checked
        too. If the trace
        ends inside a round with tool calls lacking results (a crash during tool execution),
        error results "not executed" are appended for them, keeping the history valid.
        """
        return cls(agent, brief, trace)

    def _restore(self, trace: AgentTrace) -> None:
        agent = self._agent
        cfg = agent.adapter.config
        if (trace.provider, trace.model) != (cfg.provider, cfg.model):
            raise ValueError(
                f"trace of {trace.provider}/{trace.model} cannot be resumed with {cfg.provider}/{cfg.model}"
            )
        if not trace.transcript or trace.transcript[0].get("role") != "system":
            raise ValueError("trace has no system entry")
        system = trace.transcript[0]
        if trace.prompts_version != agent.prompts.version or system.get("prompts_digest") != (
            agent.prompts.digest()
        ):
            raise ValueError("prompts differ from the recorded ones (version or digest)")
        if system.get("llm") != _llm_setup(agent):
            raise ValueError(f"LLM settings differ from the recorded ones: {system.get('llm')}")
        if system.get("content") != agent.system:
            raise ValueError("system prompt differs from the recorded one")
        if system.get("tools") != [t.model_dump(mode="json") for t in self.tools]:
            raise ValueError("tool specs differ from the recorded ones")
        self._trace = trace
        self._round = max(int(e.get("round", 0)) for e in trace.transcript)
        for entry in trace.transcript[1:]:
            if entry.get("failed"):
                continue
            if entry["role"] == "assistant" and "tokens_in" in entry:
                # mirror the estimator state of `_call` / `_append_assistant`
                self._est_base = _entry_tokens_in(entry)
                self._sent_upto = len(self.messages)
            if entry.get("discarded"):
                continue
            self.messages.append(
                Message.model_validate(
                    {
                        "role": entry["role"],
                        "content": entry.get("content", ""),
                        "tool_uses": entry.get("tool_uses") or [],
                        "tool_use_id": entry.get("tool_use_id"),
                        "is_error": bool(entry.get("is_error", False)),
                        "provider_state": entry.get("provider_state"),
                    }
                )
            )
            if entry["role"] == "assistant" and "tokens_out" in entry:
                self._est_base = (self._est_base or 0) + int(entry["tokens_out"])
                self._sent_upto = len(self.messages)
        self._close_dangling_tool_calls(RESUMED_NOT_EXECUTED)

    def _close_dangling_tool_calls(self, why: str) -> None:
        last_assistant = max((i for i, m in enumerate(self.messages) if m.role == "assistant"), default=None)
        if last_assistant is None:
            return
        answered = {m.tool_use_id for m in self.messages[last_assistant + 1 :] if m.role == "tool"}
        for tu in self.messages[last_assistant].tool_uses:
            if tu.id not in answered:
                self._tool_message(tu, None, {"error": why}, is_error=True)

    # -- public ----------------------------------------------------------------

    @property
    def trace(self) -> AgentTrace:
        return self._trace

    @property
    def decision(self) -> Decision | None:
        return self._trace.decision

    def follow_up(self, feedback: Feedback) -> Decision:
        """Append the feedback on the last decision and run the next decision round."""
        text = render_feedback(
            self._agent.prompts,
            feedback,
            self._agent.policy_cfg,
            decision_no=len(self._trace.decisions),
            baseline_p99_ms=self.brief.baseline_p99_ms,
            decision_lost=self._lost_reason(),
        )
        return self.run_round(text)

    def _lost_reason(self) -> str | None:
        """The reason the last round produced no decision because of the loop (not the model)."""
        reason = self._trace.abstain_reason
        return None if reason in (None, MODEL_ABSTAINED) else reason

    def run_round(self, user_text: str) -> Decision:
        """One decision round starting with the user message `user_text`."""
        self._round += 1
        clock = self._agent.clock
        t0 = clock()
        self._append(Message(role="user", content=user_text))
        reason: str | None
        try:
            decision = self._investigate(t0)
            reason = MODEL_ABSTAINED if decision.abstain else None
        except _Abstain as exc:
            decision = Decision(abstain=True)
            reason = exc.reason
        except Exception as exc:
            log.exception("agent_round_failed", incident_id=self.brief.incident_id)
            self._close_dangling_tool_calls(AGENT_ERROR_NOT_EXECUTED)
            decision = Decision(abstain=True)
            reason = _short(f"agent error: {type(exc).__name__}: {exc}")
        trace = self._trace
        trace.decisions.append(decision)
        trace.abstain_reasons.append(reason)
        trace.decision = decision
        trace.abstain_reason = reason
        trace.latency_ms += round((clock() - t0) * 1000)
        return decision

    # -- loop ------------------------------------------------------------------

    def _investigate(self, t0: float) -> Decision:
        forced: str | None = None
        while True:
            forced = self._limit_reason(t0)
            if forced is not None:
                break
            try:
                reply, entry = self._call(None)
            except _BudgetDenied:
                self._hit("budget")
                forced = "the API budget does not allow further investigation"
                break
            except _NoStructured as exc:  # an adapter must not raise it without a schema
                raise _Abstain(f"llm error: {exc}") from None
            if reply.stop_reason in TRUNCATED_STOPS:
                entry["discarded"] = True
                if reply.stop_reason == "refusal":
                    raise _Abstain(f"model refused (stop_reason=refusal): {_short(reply.text)}")
                forced = "the previous reply was cut off at the max_tokens limit and was discarded"
                break
            self._append_assistant(reply)
            if not reply.tool_calls:
                if reply.structured is not None:
                    try:
                        return Decision.model_validate(reply.structured)
                    except ValidationError:
                        pass  # ask for the decision in the final turn
                break
            self._execute(reply.tool_calls)
        return self._final_turn(forced, t0)

    def _limit_reason(self, t0: float) -> str | None:
        limits = self._agent.limits
        if len(self._trace.tool_calls) >= limits.max_tool_calls:
            self._hit("tool_calls")
            return f"the limit of {limits.max_tool_calls} tool calls per incident is reached"
        if self._agent.clock() - t0 >= limits.total_timeout_s:
            self._hit("timeout")
            return f"the time limit of {limits.total_timeout_s:g} s for a decision is reached"
        est_tokens = self._estimate_tokens()
        trace = self._trace
        used = trace.tokens_in + trace.tokens_cache_write + trace.tokens_cache_read + trace.tokens_out
        if used + est_tokens + EST_OUTPUT_TOKENS > limits.max_total_tokens:
            self._hit("tokens")
            return f"the token limit of {limits.max_total_tokens} per incident is reached"
        budget = self._agent.budget
        if budget is not None:
            # this call plus a final turn that re-sends its output
            need = self._estimate_usd(est_tokens) + self._estimate_usd(
                est_tokens + EST_OUTPUT_TOKENS, forced=True
            )
            total = budget.caps.total_usd
            if (
                budget.spent_incident(self.brief.incident_id) + need > budget.caps.incident_usd
                or budget.spent_today() + need > budget.caps.daily_usd
                or (total is not None and budget.spent_total() + need > total)
            ):
                self._hit("budget")
                return "the remaining API budget is reserved for the decision"
        return None

    def _estimate_usd(self, tokens_in: int, *, forced: bool = False) -> float:
        """Cost estimate of the next call with `tokens_in` input tokens (see the module docstring)."""
        cfg = self._agent.adapter.config
        out = EST_OUTPUT_TOKENS * cfg.price_out_per_m
        if not cfg.explicit_cache:
            return (tokens_in * cfg.price_in_per_m + out) / 1_000_000
        warm = self._warm[1] if self._warm and self._warm[0] == self._round and not forced else 0
        warm = min(warm, tokens_in)
        if warm:
            usd = warm * cfg.cache_read_price + (tokens_in - warm) * cfg.messages_write_price
        else:
            prefix = min(tokens_in, self._prefix_tokens())
            usd = prefix * cfg.max_input_price + (tokens_in - prefix) * cfg.messages_write_price
        return (usd + out) / 1_000_000

    def _prefix_tokens(self) -> int:
        """Estimated tokens of the system prompt + tool specs (the cached prefix)."""
        chars = len(self._agent.system) + len(_compact([t.model_dump() for t in self.tools]))
        return chars // CHARS_PER_TOKEN

    def _final_turn(self, forced: str | None, t0: float) -> Decision:
        self._append(Message(role="user", content=render_final_turn(self._agent.prompts, forced)))
        limits = self._agent.limits
        failure = "no structured decision"
        for attempt in range(1 + limits.final_turn_retries):
            if attempt > 0 and self._agent.clock() - t0 >= limits.total_timeout_s:
                self._hit("timeout")
                failure += "; no retry: time limit reached"
                break
            try:
                reply, entry = self._call(self._schema)
            except _BudgetDenied as denied:
                self._hit("budget")
                why = (
                    f"budget ({denied.cap} cap): the API budget does not allow the decision call ({failure})"
                )
                raise _Abstain(why) from None
            except _NoStructured as exc:
                failure = f"no structured decision: {exc}"
                continue
            try:
                decision = Decision.model_validate(reply.structured)
            except ValidationError as exc:
                entry["discarded"] = True
                failure = f"invalid decision: {_short(str(exc))}"
                continue
            self._append_assistant(reply)
            if reply.tool_calls:  # keep the invariant: every appended tool call gets a result
                for tu in reply.tool_calls:
                    self._tool_message(tu, None, {"error": NO_TOOLS_IN_FINAL_TURN}, is_error=True)
            return decision
        raise _Abstain(failure)

    def _execute(self, tool_uses: Sequence[ToolUse]) -> None:
        """Run the tool calls of one reply; append one result per call, in call order."""
        agent = self._agent
        over = False
        seen = {u.id for m in self.messages[:-1] for u in m.tool_uses}
        ids = [tu.id for tu in tool_uses]
        dups = sorted({i for i in ids if ids.count(i) > 1 or i in seen})
        if dups:
            log.warning("agent_duplicate_tool_use_ids", incident_id=self.brief.incident_id, ids=dups)
        for tu in tool_uses:
            if len(self._trace.tool_calls) >= agent.limits.max_tool_calls:
                over = True
                self._tool_message(tu, None, {"error": TOOL_LIMIT_ERROR}, is_error=True)
                continue
            seq = len(self._trace.tool_calls) + 1
            start = agent.clock()
            result = safe_tool_call(agent.toolbox, tu.name, tu.args)
            latency_ms = round((agent.clock() - start) * 1000)
            self._trace.tool_calls.append(
                ToolCall(
                    seq=seq,
                    tool=tu.name,
                    args=dict(tu.args),
                    result_digest=result.digest,
                    result_bytes=result.bytes,
                    latency_ms=latency_ms,
                    error=result.error,
                )
            )
            self._tool_message(tu, seq, json.loads(result.text), is_error=result.error is not None)
        if over:
            self._hit("tool_calls")

    # -- LLM call --------------------------------------------------------------

    def _estimate_tokens(self) -> int:
        """Rough input tokens of the next call (see the module docstring)."""
        new = self.messages[self._sent_upto :]
        chars = sum(len(m.content) + len(_compact([t.model_dump() for t in m.tool_uses])) for m in new)
        if self._est_base is None:
            chars += len(self._agent.system) + len(_compact([t.model_dump() for t in self.tools]))
            return chars // CHARS_PER_TOKEN
        return self._est_base + chars // CHARS_PER_TOKEN

    def _call(self, output_schema: dict[str, Any] | None) -> tuple[LLMReply, dict[str, Any]]:
        """One adapter call with budget reserve/settle and full accounting; returns the reply and
        its transcript entry. Raises `_BudgetDenied`, `_NoStructured` (reply recorded and charged)
        or `_Abstain` (the call failed without a reply). The transcript entry is written before the
        budget is settled; the settlement runs in `finally` (a failed call releases the estimate)."""
        agent = self._agent
        cfg = agent.adapter.config
        incident = self.brief.incident_id
        forced = output_schema is not None
        estimate = self._estimate_usd(self._estimate_tokens(), forced=forced)
        budget = agent.budget
        if budget is not None:
            verdict = budget.reserve(incident, estimate)
            if not verdict:
                raise _BudgetDenied(verdict.cap)
        settle = -estimate  # release the reservation unless a reply is accounted
        sent = len(self.messages)
        start = agent.clock()
        structured_error: str | None = None
        try:
            try:
                reply = agent.adapter.complete(agent.system, list(self.messages), self.tools, output_schema)
            except StructuredOutputError as exc:
                reply = exc.reply
                structured_error = str(exc)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                self._entry(
                    "assistant",
                    "",
                    failed=True,
                    error=error,
                    forced=output_schema is not None,
                    latency_ms=round((agent.clock() - start) * 1000),
                )
                if isinstance(exc, LLMUnavailable):
                    kind = "llm unavailable"
                elif isinstance(exc, LLMError):
                    kind = "llm error"
                else:
                    kind = "agent error"
                raise _Abstain(f"{kind}: {_short(error)}") from None

            usd = reply_cost_usd(reply, cfg)
            settle = usd - estimate
            trace = self._trace
            trace.tokens_in += reply.tokens_in
            trace.tokens_cache_write += reply.tokens_cache_write
            trace.tokens_cache_read += reply.tokens_cache_read
            trace.tokens_out += reply.tokens_out
            trace.cost_usd += usd
            self._est_base = reply.tokens_in_total
            self._sent_upto = sent
            self._warm = None if forced else (self._round, reply.tokens_in_total)
            entry = self._entry(
                "assistant",
                reply.text,
                tool_uses=reply.tool_calls,
                provider_state=reply.provider_state,
                tokens_in=reply.tokens_in,
                tokens_cache_write=reply.tokens_cache_write,
                tokens_cache_write_1h=reply.tokens_cache_write_1h,
                tokens_cache_read=reply.tokens_cache_read,
                tokens_out=reply.tokens_out,
                latency_ms=reply.latency_ms,
                stop_reason=reply.stop_reason,
                raw=reply.raw,
                structured=reply.structured,
                cost_usd=usd,
                forced=forced,
                discarded=structured_error is not None,
                error=structured_error,
            )
        finally:
            if budget is not None and settle:
                budget.charge(incident, settle)
        if structured_error is not None:
            raise _NoStructured(structured_error)
        return reply, entry

    # -- history and record ----------------------------------------------------

    def _append(self, message: Message, **extra: Any) -> None:
        self.messages.append(message)
        self._entry(
            message.role,
            message.content,
            tool_uses=message.tool_uses,
            tool_use_id=message.tool_use_id,
            is_error=message.is_error,
            **extra,
        )

    def _append_assistant(self, reply: LLMReply) -> None:
        """Append an already recorded reply to the history (its transcript entry exists)."""
        self.messages.append(
            Message(
                role="assistant",
                content=reply.text,
                tool_uses=list(reply.tool_calls),
                provider_state=reply.provider_state,
            )
        )
        self._est_base = (self._est_base or 0) + reply.tokens_out
        self._sent_upto = len(self.messages)

    def _tool_message(self, tu: ToolUse, seq: int | None, result: Any, *, is_error: bool) -> None:
        content = _compact({"seq": seq, "tool": tu.name, "result": result})
        self._append(
            Message(role="tool", content=content, tool_use_id=tu.id, is_error=is_error),
            seq=seq,
            tool=tu.name,
        )

    def _entry(
        self,
        role: Role,
        content: str,
        *,
        tool_uses: Sequence[ToolUse] = (),
        tool_use_id: str | None = None,
        is_error: bool = False,
        provider_state: dict[str, Any] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "role": role,
            "content": content,
            "tool_uses": [t.model_dump(mode="json") for t in tool_uses],
            "tool_use_id": tool_use_id,
            "is_error": is_error,
            "provider_state": provider_state,
            "round": self._round,
            **extra,
        }
        trace = self._trace
        index = len(trace.transcript)
        trace.transcript.append(entry)
        trace.turns.append(
            LLMTurn(
                seq=len(trace.turns) + 1,
                role=role,
                content_ref=f"transcript[{index}]",
                tokens_in=int(extra.get("tokens_in", 0)),
                tokens_out=int(extra.get("tokens_out", 0)),
                latency_ms=int(extra.get("latency_ms", 0)),
            )
        )
        return entry

    def _hit(self, limit: str) -> None:
        if limit not in self._trace.limits_hit:
            self._trace.limits_hit.append(limit)


__all__ = ["Agent", "AgentLimits", "AgentSession", "Feedback", "IncidentBrief", "Role", "ToolProvider"]
