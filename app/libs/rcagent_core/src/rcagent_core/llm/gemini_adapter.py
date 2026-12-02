"""Gemini adapter (Gemini Developer API, official `google-genai` SDK).

Request shape for the fixed configuration (`configs/llms.yaml` `gemini`: `gemini-3.7-flash` on the
paid tier, restored 2026-10-07 after a day on the free tier, ADR-003; ADR-022 material):

- `GenerateContentConfig(system_instruction, temperature=cfg.temperature (not sent when null -
  the configuration uses the provider default, as Gemini 3 guidance warns that low temperature
  degrades reasoning), max_output_tokens=cfg.max_tokens, tools=[Tool(function_declarations=[...])],
  thinking_config=ThinkingConfig(thinking_level=options.thinking_level))`. Gemini 3 models think
  by default; `llms.yaml` fixes the level to `LOW` (the counterpart of Claude's effort `low`);
  thinking counts against `max_output_tokens`. Automatic function calling is disabled: the agent
  loop executes the tools itself.
- Tool argument schemas go as raw JSON Schema (`parameters_json_schema`) after `sanitize_schema`,
  which removes the annotation keys the Gemini schema subset rejects or ignores (`$schema`, `$id`,
  `title`, `default`, `examples`, ...); see `_DROP_KEYS`.
- **Structured final answer:** `response_mime_type="application/json"` +
  `response_json_schema=<sanitized schema>` with function calling switched off for that turn
  (`FunctionCallingConfig(mode=NONE)`); the tool declarations stay so that earlier function calls
  in the history remain valid. The JSON text is parsed into `structured`. The agent sends
  `schemas.decision_output_schema()`, which `sanitize_schema` leaves unchanged.
- **Thought signatures are replayed unchanged.** Gemini 3 attaches a `thought_signature` to
  function-call parts and requires it back on the next request. Every reply carries the native
  model `Content` (JSON, signatures base64) in `LLMReply.provider_state`; the agent copies it into
  the assistant `Message` and the adapter replays it verbatim when provider and configured model
  match. A model turn without it (built by hand, or from another model) is rendered from
  `content` / `tool_uses` with the documented placeholder signature
  `skip_thought_signature_validator` on its first function call.
- Function calls without an id (the Developer API usually omits it) get a generated id
  (`gemini-<hex>`); tool results are matched back to the call's function name, and generated ids
  are never sent to the API.
- Tokens: `tokens_cache_read = cached_content_token_count` (Gemini's implicit caching: automatic,
  no request change, no storage charge; billed at the context-caching rate,
  `price_cache_read_per_m` in llms.yaml), `tokens_in = prompt_token_count - cached_content_token_count
  (+ tool_use_prompt_token_count)` (the uncached remainder), `tokens_out = candidates_token_count +
  thoughts_token_count` - thought tokens are billed as output, so they are counted as output for
  cost. Gemini has no cache-write charge for implicit caching (`tokens_cache_write` = 0).

Rate limits (ADR-003; limits apply per project and model, RPD resets at midnight Pacific). Built for
the free tier (5 RPM, 20 RPD measured 2026-10-07); kept on the paid tier, where `options.rpm` is set
to a safe client-side ceiling and a 429 is not expected:

- **Client-side RPM limiter.** `options.rpm` (llms.yaml) gives the minimum interval between two
  requests to the model, `60 / rpm` s, enforced process-wide (one `MinIntervalLimiter` per model,
  thread-safe: a slot is reserved under a lock, the wait happens outside it). Every request waits for
  its slot, retries included. `options.rpm` is not sent to the API.
- **429 RESOURCE_EXHAUSTED** is handled apart from the transient retries of `_common` (overload,
  i.e. 503 `UNAVAILABLE`: up to 6 attempts with 2-30 s backoff; 408 / other 5xx / transport errors:
  3 attempts): the error details are read (`google.rpc.QuotaFailure` violations
  with `quotaId` / `quotaValue`, `google.rpc.RetryInfo.retryDelay`). A violated per-day quota
  (`quotaId` containing `PerDay`) raises `LLMUnavailable("gemini daily quota exhausted: ...")` at
  once: nothing will succeed before the reset, so the incident ends as an infrastructure error and
  the matrix halts (`runner matrix`). Any other 429 (per-minute requests or tokens) is waited out:
  `retryDelay` (+1 s; `DEFAULT_QUOTA_DELAY_S` when absent) and the request is repeated, up to
  `MAX_QUOTA_WAIT_S` of such waits per call, after which `LLMError` is raised. The waits are recorded
  in `raw["_rate_wait_s"]` (limiter) and `raw["_quota_waits_s"]` (429s); `latency_ms` excludes them.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
import httpx2
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from rcagent_core.llm._common import (
    OVERLOAD_RETRY_DELAYS_S,
    OVERLOAD_STATUS,
    RETRY_DELAYS_S,
    TIMEOUT_S,
    call_with_retries,
    finalize,
    native_state,
    parse_json_object,
    tool_result_value,
)
from rcagent_core.llm.base import (
    LLMConfig,
    LLMError,
    LLMReply,
    LLMUnavailable,
    Message,
    ToolSpec,
    ToolUse,
)

# Transport failures (timeouts, connection/protocol errors) of either HTTP stack google-genai uses.
_TRANSIENT: tuple[type[Exception], ...] = (httpx.TransportError, httpx2.TransportError)

PROVIDER = "google"
API_KEY_ENV = "GOOGLE_API_KEY"
SKIP_SIGNATURE = b"skip_thought_signature_validator"
GENERATED_ID_PREFIX = "gemini-"
_RETRYABLE_STATUS = {408}  # 429 is the quota handling's (module docstring), not a transient retry
QUOTA_STATUS = 429
MAX_QUOTA_WAIT_S = 120.0  # bound of the per-minute 429 waits of one call
DEFAULT_QUOTA_DELAY_S = 20.0  # a per-minute 429 without RetryInfo
QUOTA_DELAY_MARGIN_S = 1.0
_REFUSAL = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"}

# JSON Schema keys the Gemini schema subset rejects or ignores; dropped recursively.
_DROP_KEYS = frozenset(
    {"$schema", "$id", "$comment", "title", "default", "examples", "readOnly", "writeOnly", "deprecated"}
)
_SCHEMA_MAPS = frozenset({"properties", "$defs", "definitions", "patternProperties"})


def sanitize_schema(schema: Any) -> Any:
    """A copy of a JSON Schema without the keys in `_DROP_KEYS` (property names are kept)."""
    if isinstance(schema, list):
        return [sanitize_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _DROP_KEYS:
            continue
        if key in _SCHEMA_MAPS and isinstance(value, dict):
            out[key] = {name: sanitize_schema(sub) for name, sub in value.items()}
        else:
            out[key] = sanitize_schema(value)
    return out


# ---------------------------------------------------------------------- rate limits


class MinIntervalLimiter:
    """At most one request per `interval_s`, across threads: `wait()` reserves the next free slot
    under a lock and sleeps (outside the lock) until it; returns the seconds waited."""

    def __init__(
        self,
        interval_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.interval_s = interval_s
        self.clock = clock
        self.sleep = sleep
        self._lock = threading.Lock()
        self._next = float("-inf")

    def wait(self) -> float:
        with self._lock:
            now = self.clock()
            slot = max(now, self._next)
            self._next = slot + self.interval_s
        delay = slot - now
        if delay > 0:
            self.sleep(delay)
        return max(0.0, delay)


_LIMITERS: dict[str, MinIntervalLimiter] = {}
_LIMITERS_LOCK = threading.Lock()


def limiter_for(model: str, rpm: float | None) -> MinIntervalLimiter | None:
    """The process-wide limiter of `model` at `rpm` requests per minute (None: no limit)."""
    if not rpm:
        return None
    interval = 60.0 / float(rpm)
    with _LIMITERS_LOCK:
        limiter = _LIMITERS.get(model)
        if limiter is None or limiter.interval_s != interval:
            limiter = _LIMITERS[model] = MinIntervalLimiter(interval)
        return limiter


@dataclass(frozen=True)
class QuotaError:
    """What a 429 RESOURCE_EXHAUSTED says: the violated quotas and the suggested retry delay."""

    retry_delay_s: float | None
    violations: tuple[tuple[str, str], ...]  # (quotaId, quotaValue)
    message: str

    @property
    def daily(self) -> bool:
        if self.violations:
            return any("perday" in qid.lower() for qid, _ in self.violations)
        return "per day" in self.message.lower() or "perday" in self.message.lower()

    def describe(self) -> str:
        quotas = ", ".join(f"{qid}={value}" for qid, value in self.violations) or self.message[:120]
        delay = f"; retryDelay {self.retry_delay_s:g} s" if self.retry_delay_s is not None else ""
        return f"{quotas}{delay}"


_DURATION = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)s\s*$")


def quota_error(exc: Exception) -> QuotaError | None:
    """The `QuotaError` of a Gemini 429, else None."""
    if not isinstance(exc, genai_errors.APIError) or exc.code != QUOTA_STATUS:
        return None
    body = exc.details if isinstance(exc.details, dict) else {}
    error = body.get("error", body)
    error = error if isinstance(error, dict) else {}
    delay: float | None = None
    violations: list[tuple[str, str]] = []
    for item in error.get("details") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("@type", ""))
        if kind.endswith("RetryInfo"):
            match = _DURATION.match(str(item.get("retryDelay", "")))
            delay = float(match.group(1)) if match else None
        elif kind.endswith("QuotaFailure"):
            for v in item.get("violations") or []:
                if isinstance(v, dict):
                    violations.append((str(v.get("quotaId", "")), str(v.get("quotaValue", ""))))
    return QuotaError(retry_delay_s=delay, violations=tuple(violations), message=str(exc.message or ""))


class GeminiAdapter:
    """`LLMAdapter` over the Gemini API (see the module docstring for the shape)."""

    def __init__(self, cfg: LLMConfig, env: Mapping[str, str], *, client: Any = None) -> None:
        self.config = cfg
        self._key = env.get(API_KEY_ENV, "")
        if client is None:
            if not self._key:
                raise LLMUnavailable(f"{API_KEY_ENV} is not set; the Gemini configuration cannot run")
            client = genai.Client(
                api_key=self._key,
                http_options=types.HttpOptions(
                    timeout=int(TIMEOUT_S * 1000),  # milliseconds
                    retry_options=types.HttpRetryOptions(attempts=1),  # retries are ours
                ),
            )
        self._client = client
        self.retry_delays: tuple[float, ...] = RETRY_DELAYS_S
        self.overload_delays: tuple[float, ...] = OVERLOAD_RETRY_DELAYS_S
        self.sleep = time.sleep
        self.limiter: MinIntervalLimiter | None = limiter_for(cfg.model, cfg.options.get("rpm"))
        self.max_quota_wait_s = MAX_QUOTA_WAIT_S

    # ------------------------------------------------------------------ request

    def build_config(
        self, system: str, tools: list[ToolSpec], output_schema: dict[str, Any] | None
    ) -> types.GenerateContentConfig:
        config = types.GenerateContentConfig(
            system_instruction=system,
            max_output_tokens=self.config.max_tokens,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        if self.config.temperature is not None:
            config.temperature = self.config.temperature
        level = self.config.options.get("thinking_level")
        if level is not None:
            config.thinking_config = types.ThinkingConfig(thinking_level=types.ThinkingLevel(level))
        if tools:
            config.tools = [types.Tool(function_declarations=[map_tool(t) for t in tools])]
        if output_schema is not None:
            config.response_mime_type = "application/json"
            config.response_json_schema = sanitize_schema(output_schema)
            if tools:
                config.tool_config = types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(
                        mode=types.FunctionCallingConfigMode.NONE
                    )
                )
        return config

    # ------------------------------------------------------------------ call

    def complete(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        output_schema: dict[str, Any] | None,
    ) -> LLMReply:
        config = self.build_config(system, tools, output_schema)
        contents = map_messages(messages, self.config.model)
        waits = _Waits()
        attempted = call_with_retries(
            lambda: self._generate(contents, config, waits),
            provider=PROVIDER,
            is_retryable=is_retryable,
            is_overload=is_overload,
            describe=describe_error,
            secrets=[self._key],
            delays=self.retry_delays,
            overload_delays=self.overload_delays,
            sleep=self.sleep,
        )
        # latency of the last attempt's API time only: its limiter / 429 waits are not model latency
        attempted = replace(attempted, latency_ms=max(0, attempted.latency_ms - round(waits.last_s * 1000)))
        reply = parse_response(attempted.value, self.config.model, output_schema is not None)
        sent = config.model_dump(
            mode="json", exclude_none=True, exclude={"system_instruction", "tools", "http_options"}
        )
        return finalize(
            reply,
            attempted,
            request={"model": self.config.model, **sent},
            structured_required=output_schema is not None,
            extra={"_rate_wait_s": round(waits.rate_s, 3), "_quota_waits_s": waits.quota_s},
        )

    def _generate(
        self, contents: list[types.Content], config: types.GenerateContentConfig, waits: _Waits
    ) -> types.GenerateContentResponse:
        """One attempt of `call_with_retries`: the request, spaced by the RPM limiter, repeated over
        per-minute 429s (module docstring)."""
        waits.last_s = 0.0
        while True:
            if self.limiter is not None:
                waited = self.limiter.wait()
                waits.rate_s += waited
                waits.last_s += waited
            quota: QuotaError | None = None
            try:
                return self._client.models.generate_content(  # type: ignore[no-any-return]
                    model=self.config.model, contents=contents, config=config
                )
            except genai_errors.APIError as exc:
                quota = quota_error(exc)
                if quota is None:
                    raise
            # outside the `except`: the SDK exception (request, headers) is not chained
            if quota.daily:
                raise LLMUnavailable(f"gemini daily quota exhausted: {quota.describe()}")
            delay = (
                quota.retry_delay_s if quota.retry_delay_s is not None else DEFAULT_QUOTA_DELAY_S
            ) + QUOTA_DELAY_MARGIN_S
            if sum(waits.quota_s) + delay > self.max_quota_wait_s:
                raise LLMError(
                    f"{PROVIDER}: rate limited (HTTP 429 RESOURCE_EXHAUSTED: {quota.describe()}) after "
                    f"{sum(waits.quota_s):.0f} s of waiting (bound {self.max_quota_wait_s:.0f} s)"
                )
            self.sleep(delay)
            waits.quota_s.append(round(delay, 3))
            waits.last_s += delay


@dataclass
class _Waits:
    """Waits of one `complete` call: limiter spacing, per-minute 429 sleeps, those of the last attempt."""

    rate_s: float = 0.0
    quota_s: list[float] = field(default_factory=list)
    last_s: float = 0.0


# ---------------------------------------------------------------------- mapping helpers


def map_tool(tool: ToolSpec) -> types.FunctionDeclaration:
    return types.FunctionDeclaration(
        name=tool.name,
        description=tool.description,
        parameters_json_schema=sanitize_schema(tool.input_schema),
    )


def map_messages(messages: list[Message], model: str) -> list[types.Content]:
    """Provider-neutral messages -> Gemini `contents` (tool results merge into one user turn)."""
    names: dict[str, str] = {}
    out: list[types.Content] = []
    for msg in messages:
        if msg.role == "assistant":
            names.update({tu.id: tu.name for tu in msg.tool_uses})
            out.append(native_content(msg, model) or model_content(msg))
        elif msg.role == "tool":
            call_id = msg.tool_use_id or ""
            value = tool_result_value(msg.content)
            response = {"error": value} if msg.is_error else {"output": value}
            part = types.Part(
                function_response=types.FunctionResponse(
                    id=_api_id(call_id), name=names.get(call_id, ""), response=response
                )
            )
            _append_user_part(out, part, merge=True)
        else:
            _append_user_part(out, types.Part(text=msg.content), merge=_last_is_tool(out))
    return out


def native_content(msg: Message, model: str) -> types.Content | None:
    """The verbatim model `Content` of a turn this provider and model produced, if recorded."""
    state = native_state(msg.provider_state, PROVIDER, model)
    if not state or not state.get("content"):
        return None
    # JSON validation decodes the base64 thought signatures back to bytes.
    return types.Content.model_validate_json(json.dumps(state["content"]))


def model_content(msg: Message) -> types.Content:
    parts: list[types.Part] = []
    if msg.content:
        parts.append(types.Part(text=msg.content))
    for i, tu in enumerate(msg.tool_uses):
        parts.append(
            types.Part(
                function_call=types.FunctionCall(id=_api_id(tu.id), name=tu.name, args=tu.args),
                thought_signature=SKIP_SIGNATURE if i == 0 else None,
            )
        )
    if not parts:
        parts.append(types.Part(text="(no content)"))
    return types.Content(role="model", parts=parts)


def _api_id(call_id: str) -> str | None:
    """The id to send to the API: None for ids the adapter generated."""
    return None if not call_id or call_id.startswith(GENERATED_ID_PREFIX) else call_id


def _append_user_part(out: list[types.Content], part: types.Part, *, merge: bool) -> None:
    if merge and out and out[-1].role == "user" and out[-1].parts is not None:
        out[-1].parts.append(part)
    else:
        out.append(types.Content(role="user", parts=[part]))


def _last_is_tool(out: list[types.Content]) -> bool:
    return bool(
        out and out[-1].role == "user" and any(p.function_response is not None for p in out[-1].parts or [])
    )


def parse_response(
    response: types.GenerateContentResponse, model: str, structured_required: bool
) -> LLMReply:
    """The reply of one response; `latency_ms`, `_request` and the structure check: `finalize`."""
    candidate = response.candidates[0] if response.candidates else None
    content = candidate.content if candidate is not None else None
    texts: list[str] = []
    calls: list[ToolUse] = []
    for part in (content.parts if content is not None else None) or []:
        if part.function_call is not None:
            fc = part.function_call
            call_id = fc.id or f"{GENERATED_ID_PREFIX}{uuid.uuid4().hex[:12]}"
            calls.append(ToolUse(id=call_id, name=fc.name or "", args=dict(fc.args or {})))
        elif part.text is not None and not part.thought:
            texts.append(part.text)
    text = "".join(texts)
    stop_reason = _stop_reason(response, candidate, calls)
    structured = parse_json_object(text) if structured_required else None
    usage = response.usage_metadata
    tokens_in = tokens_out = cached = 0
    if usage is not None:
        cached = usage.cached_content_token_count or 0
        prompt = usage.prompt_token_count or 0  # includes the cached tokens
        tokens_in = max(0, prompt - cached) + (usage.tool_use_prompt_token_count or 0)
        tokens_out = (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
    state = None
    if content is not None:
        state = {
            "provider": PROVIDER,
            "model": model,  # the configured id; the served version is `raw["model_version"]`
            "content": content.model_dump(mode="json", exclude_none=True),
        }
    return LLMReply(
        text=text,
        tool_calls=calls,
        structured=structured,
        tokens_in=tokens_in,
        tokens_cache_read=cached,
        tokens_out=tokens_out,
        latency_ms=0,
        stop_reason=stop_reason,
        raw=response.model_dump(mode="json", exclude_none=True),
        provider_state=state,
    )


def _stop_reason(
    response: types.GenerateContentResponse, candidate: types.Candidate | None, calls: list[ToolUse]
) -> str:
    """Normalized: tool_use | end_turn | max_tokens | refusal | <finish reason, lower case>.

    `tool_use` only when the turn ended normally (STOP or no reason) with function calls; a
    truncated or blocked turn surfaces its own reason even if it contains a function call.
    """
    if candidate is None:
        feedback = response.prompt_feedback
        return "refusal" if feedback is not None and feedback.block_reason else "unknown"
    reason = candidate.finish_reason
    name = reason.value if reason is not None else "STOP"
    if name in ("STOP", "FINISH_REASON_UNSPECIFIED"):
        return "tool_use" if calls else "end_turn"
    if name == "MAX_TOKENS":
        return "max_tokens"
    if name in _REFUSAL:
        return "refusal"
    return name.lower()


# ---------------------------------------------------------------------- errors


def is_retryable(exc: Exception) -> bool:
    if isinstance(exc, _TRANSIENT):
        return True
    if isinstance(exc, genai_errors.APIError):
        return exc.code in _RETRYABLE_STATUS or exc.code >= 500
    return False


def is_overload(exc: Exception) -> bool:
    """Overload class (shared retry schedule, `_common`): HTTP 503 / status `UNAVAILABLE`
    ("The model is overloaded" / "high demand") and HTTP 504 / `DEADLINE_EXCEEDED` — on
    07.10.2026 the 504s came interleaved with 503 runs on the same capacity shortage
    (ADR-022, decision 07.10)."""
    return isinstance(exc, genai_errors.APIError) and (
        exc.code in OVERLOAD_STATUS or exc.code == 504 or exc.status in ("UNAVAILABLE", "DEADLINE_EXCEEDED")
    )


def describe_error(exc: Exception) -> str:
    if isinstance(exc, genai_errors.APIError):
        return f"{type(exc).__name__} (HTTP {exc.code} {exc.status or ''}): {exc.message or ''}"
    return f"{type(exc).__name__}: {exc}"
