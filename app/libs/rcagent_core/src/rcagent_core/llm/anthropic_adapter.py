"""Claude adapter (Anthropic Messages API, official `anthropic` SDK).

Request shape for the fixed configuration `claude-sonnet-5-5` (ADR-022 material; constraints
from the Anthropic API reference for this model as of 2026-10, via the claude-api skill):

- **Sampling parameters.** Claude Sonnet 5.5 rejects non-default `temperature` / `top_p` /
  `top_k` with HTTP 400, so `llms.yaml` sets `temperature: null` and nothing is sent; a non-null
  value would be sent as configured. Run-to-run variance is therefore measured, not suppressed
  (protocol: >= 10 runs per cell).
- **Thinking.** On this model thinking cannot be disabled (`{"type": "disabled"}` is a 400;
  `{"type": "between_tools"}` is the lowest setting). `options.thinking` (`{"type": "adaptive",
  "display": "summarized"}`) and `options.effort` (`low`) are sent as `thinking` and
  `output_config.effort`. `display` only controls visibility - thinking is billed the same under
  every setting - and `summarized` makes the thinking blocks readable in the audit trail (the
  default `omitted` returns them empty). Thinking counts against `max_tokens` (a ceiling of 8000;
  cost is bounded by the incident cap).
- **Structured final answer: native structured outputs, not a forced tool.** Claude Sonnet 5.5
  rejects forced tool use (`tool_choice` `{"type": "any"}` / `{"type": "tool"}` return a 400 on
  this model, with or without thinking), so a `submit_decision` tool cannot be forced. On the
  final turn the adapter sets `output_config.format = {"type": "json_schema", "schema": ...}`
  (the schema passed through the SDK's `transform_schema`, which adds `additionalProperties:
  false` everywhere and moves unsupported constraints such as `minimum`/`maximum` into the
  description) and `tool_choice = {"type": "none"}`; the API then guarantees that the text block
  is JSON valid against that schema. Structured outputs work together with thinking. The agent
  sends `schemas.decision_output_schema()`, which is already in the strict form, so
  `transform_schema` leaves it unchanged.
- **Thinking blocks are replayed unchanged ("preserved thinking").** A thinking block's signature
  binds it to the model and to the conversation prefix (system prompt, tool set, earlier
  messages); the next requests must send the assistant turn back verbatim, and editing history or
  the tool list invalidates later blocks. Every reply therefore carries its native content blocks
  in `LLMReply.provider_state`; the agent copies them into the assistant `Message`, and the
  adapter replays them verbatim when provider and configured model match (otherwise, or when
  absent, it rebuilds the turn from text + `tool_use` blocks, without thinking). The final
  turn changes only `output_config` and `tool_choice`, which does not invalidate blocks; callers
  must pass the same `tools` list on every call of one conversation.
- No server-side refusal fallback (`fallbacks`) is configured: it would route a declined request
  to another model, which the fixed-configuration protocol forbids. A refusal surfaces as
  `stop_reason == "refusal"` (and `StructuredOutputError` when structured output was required).
- **Prompt caching** (`options.cache = {prefix_ttl, messages_ttl}`, each "5m" | "1h" | null;
  absent = no caching; ADR-022). It changes the price of input tokens, never the request content:
  the same system prompt, tools and messages are sent with `cache_control` markers. Up to three
  breakpoints (the API allows four), rendered in the order tools → system → messages:
  1. the last tool definition (`prefix_ttl`) - identical on every call of the incident (they
     differ between incidents: the `service` enum is the incident's investigation scope), and the
     only part whose cache survives the structured final turn (changing `output_config.format`
     invalidates the system and messages caches, `tool_choice` the messages cache);
  2. the system prompt, sent as one text block (`prefix_ttl`), on investigation turns;
  3. the last content block of the last message (`messages_ttl`), on investigation turns - each
     call re-reads the conversation the previous call wrote and writes only what was appended.
  The structured final turn carries only breakpoint 1: a write of its system / messages variant
  could be read only by an identical retry (the next round's turns differ in format and
  `tool_choice`, and start after the action's verification, > 5 min later), so it would cost the
  write premium for nothing; those tokens are billed as plain input.
  Longer TTLs must come first (`prefix_ttl` >= `messages_ttl`). Prefixes shorter than the model's
  minimum (512 tokens on Claude Sonnet 5.5, 4096 on Claude Haiku 4.5) are silently not cached.
  Usage is recorded per reply: `tokens_in` = `usage.input_tokens` (uncached remainder),
  `tokens_cache_write` = `cache_creation_input_tokens` (`tokens_cache_write_1h` its 1-hour part,
  `usage.cache_creation.ephemeral_1h_input_tokens`), `tokens_cache_read` =
  `cache_read_input_tokens`; `raw["_request"]["_cache_breakpoints"]` records which breakpoints were
  sent with which TTL.
- **Per-model capabilities come from `options`, not from this module:** `thinking`, `effort` and
  `temperature` are sent only when configured. Claude Haiku 4.5 (dev/smoke configuration
  `claude-haiku`) takes no `effort` (a 400 on that model) and no adaptive thinking, so its options
  hold only `cache`; structured outputs and `tool_choice` `none` work on both models.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

import anthropic

from rcagent_core.llm._common import (
    OVERLOAD_RETRY_DELAYS_S,
    OVERLOAD_STATUS,
    RETRY_DELAYS_S,
    TIMEOUT_S,
    call_with_retries,
    finalize,
    native_state,
    parse_json_object,
)
from rcagent_core.llm.base import (
    LLMConfig,
    LLMReply,
    LLMUnavailable,
    Message,
    ToolSpec,
    ToolUse,
)

PROVIDER = "anthropic"
API_KEY_ENV = "ANTHROPIC_API_KEY"
_RETRYABLE_STATUS = {408, 409, 429}
_REQUEST_ONLY = ("system", "tools", "messages")  # recorded elsewhere in the transcript
CACHE_TTLS = ("5m", "1h")  # Anthropic `cache_control.ttl` values, shortest first
# Content block types that accept `cache_control` (thinking blocks do not).
_CACHEABLE_BLOCKS = frozenset({"text", "tool_result", "tool_use", "image", "document"})


def cache_ttls(options: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """(`prefix_ttl`, `messages_ttl`) of `options.cache`; (None, None) when caching is off.

    Raises `ValueError` for an unknown TTL or a messages TTL longer than the prefix TTL (the API
    requires longer-TTL breakpoints before shorter ones).
    """
    cache = options.get("cache")
    if not cache:
        return None, None
    if not isinstance(cache, Mapping) or set(cache) - {"prefix_ttl", "messages_ttl"}:
        raise ValueError(f"options.cache must be {{prefix_ttl, messages_ttl}}, got {cache!r}")
    prefix, messages = cache.get("prefix_ttl"), cache.get("messages_ttl")
    for ttl in (prefix, messages):
        if ttl is not None and ttl not in CACHE_TTLS:
            raise ValueError(f"cache TTL must be one of {CACHE_TTLS} or null, got {ttl!r}")
    if prefix is not None and messages is not None and CACHE_TTLS.index(messages) > CACHE_TTLS.index(prefix):
        raise ValueError("options.cache: messages_ttl must not be longer than prefix_ttl")
    return prefix, messages


def _marker(ttl: str) -> dict[str, str]:
    return {"type": "ephemeral", "ttl": ttl}


class AnthropicAdapter:
    """`LLMAdapter` over the Anthropic Messages API (see the module docstring for the shape)."""

    def __init__(self, cfg: LLMConfig, env: Mapping[str, str], *, client: Any = None) -> None:
        self.config = cfg
        self._prefix_ttl, self._messages_ttl = cache_ttls(cfg.options)
        self._key = env.get(API_KEY_ENV, "")
        if client is None:
            if not self._key:
                raise LLMUnavailable(f"{API_KEY_ENV} is not set; the Claude configuration cannot run")
            client = anthropic.Anthropic(api_key=self._key, timeout=TIMEOUT_S, max_retries=0)
        self._client = client
        self.retry_delays: tuple[float, ...] = RETRY_DELAYS_S
        self.overload_delays: tuple[float, ...] = OVERLOAD_RETRY_DELAYS_S
        self.sleep = time.sleep

    # ------------------------------------------------------------------ request

    def build_request(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        output_schema: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """The `messages.create` keyword arguments for one turn."""
        return self._build(system, messages, tools, output_schema)[0]

    def _build(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        output_schema: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], dict[str, str | None] | None]:
        """(request kwargs, the TTL of each cache breakpoint sent, or None when caching is off)."""
        opts = self.config.options
        prefix_ttl = self._prefix_ttl
        messages_ttl = self._messages_ttl if output_schema is None else None
        mapped = map_messages(messages, self.config.model)
        breakpoints: dict[str, str | None] = {"tools": None, "system": None, "messages": None}
        if messages_ttl is not None and mark_last_block(mapped, _marker(messages_ttl)):
            breakpoints["messages"] = messages_ttl
        params: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": self.config.max_tokens,
            "system": system,
            "messages": mapped,
        }
        if prefix_ttl is not None and system and output_schema is None:
            params["system"] = [{"type": "text", "text": system, "cache_control": _marker(prefix_ttl)}]
            breakpoints["system"] = prefix_ttl
        if self.config.temperature is not None:
            params["temperature"] = self.config.temperature
        if "thinking" in opts:
            params["thinking"] = opts["thinking"]
        output_config: dict[str, Any] = {}
        if "effort" in opts:
            output_config["effort"] = opts["effort"]
        if tools:
            params["tools"] = [map_tool(t) for t in tools]
            if prefix_ttl is not None:
                params["tools"][-1]["cache_control"] = _marker(prefix_ttl)
                breakpoints["tools"] = prefix_ttl
        if output_schema is not None:
            output_config["format"] = {
                "type": "json_schema",
                "schema": anthropic.transform_schema(output_schema),
            }
            if tools:
                params["tool_choice"] = {"type": "none"}
        if output_config:
            params["output_config"] = output_config
        caching = prefix_ttl is not None or self._messages_ttl is not None
        return params, (breakpoints if caching else None)

    # ------------------------------------------------------------------ call

    def complete(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        output_schema: dict[str, Any] | None,
    ) -> LLMReply:
        params, breakpoints = self._build(system, messages, tools, output_schema)
        request = {k: v for k, v in params.items() if k not in _REQUEST_ONLY}
        if breakpoints is not None:
            request["_cache_breakpoints"] = breakpoints
        attempted = call_with_retries(
            lambda: self._client.messages.create(**params),
            provider=PROVIDER,
            is_retryable=is_retryable,
            is_overload=is_overload,
            describe=describe_error,
            secrets=[self._key],
            delays=self.retry_delays,
            overload_delays=self.overload_delays,
            sleep=self.sleep,
        )
        response = attempted.value
        reply = parse_response(response, self.config.model, output_schema is not None)
        return finalize(
            reply,
            attempted,
            request=request,
            structured_required=output_schema is not None,
            extra={"_request_id": getattr(response, "_request_id", None)},
        )


# ---------------------------------------------------------------------- mapping helpers


def map_tool(tool: ToolSpec) -> dict[str, Any]:
    return {"name": tool.name, "description": tool.description, "input_schema": tool.input_schema}


def map_messages(messages: list[Message], model: str) -> list[dict[str, Any]]:
    """Provider-neutral messages -> Anthropic `messages` (tool results merge into user turns)."""
    out: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "assistant":
            content = native_blocks(msg, model) or assistant_blocks(msg)
            out.append({"role": "assistant", "content": content})
        elif msg.role == "tool":
            block: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": msg.tool_use_id or "",
                "content": msg.content,
            }
            if msg.is_error:
                block["is_error"] = True
            _append_user_block(out, block, merge=True)
        else:
            _append_user_block(out, {"type": "text", "text": msg.content}, merge=_last_is_tool(out))
    return out


def native_blocks(msg: Message, model: str) -> list[dict[str, Any]] | None:
    """The verbatim content blocks of a turn this provider and model produced, if recorded."""
    state = native_state(msg.provider_state, PROVIDER, model)
    blocks = state.get("content") if state else None
    return [dict(b) for b in blocks] if isinstance(blocks, list) and blocks else None


def assistant_blocks(msg: Message) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if msg.content:
        blocks.append({"type": "text", "text": msg.content})
    blocks.extend(
        {"type": "tool_use", "id": tu.id, "name": tu.name, "input": tu.args} for tu in msg.tool_uses
    )
    if not blocks:
        blocks.append({"type": "text", "text": "(no content)"})  # the API rejects empty turns
    return blocks


def mark_last_block(messages: list[dict[str, Any]], marker: dict[str, str]) -> bool:
    """Put `cache_control` on the last content block of the last message (a copy of the block) when
    that message is a user turn (the agent's requests always end with one); False otherwise or when
    the block does not accept it."""
    if not messages or messages[-1].get("role") != "user":
        return False
    if not isinstance(messages[-1].get("content"), list) or not messages[-1]["content"]:
        return False
    content = messages[-1]["content"]
    if content[-1].get("type") not in _CACHEABLE_BLOCKS:
        return False
    content[-1] = {**content[-1], "cache_control": marker}
    return True


def _last_is_tool(out: list[dict[str, Any]]) -> bool:
    if not out or out[-1]["role"] != "user":
        return False
    content = out[-1]["content"]
    return isinstance(content, list) and any(b.get("type") == "tool_result" for b in content)


def _append_user_block(out: list[dict[str, Any]], block: dict[str, Any], *, merge: bool) -> None:
    if merge and out and out[-1]["role"] == "user":
        out[-1]["content"].append(block)
    else:
        out.append({"role": "user", "content": [block]})


def parse_response(response: Any, model: str, structured_required: bool) -> LLMReply:
    """The reply of one response; `latency_ms`, `_request` and the structure check: `finalize`."""
    texts: list[str] = []
    calls: list[ToolUse] = []
    for block in response.content:
        if block.type == "text":
            texts.append(block.text)
        elif block.type == "tool_use":
            calls.append(ToolUse(id=block.id, name=block.name, args=dict(block.input or {})))
    text = "".join(texts)
    stop_reason = str(response.stop_reason or "unknown")
    structured = parse_json_object(text) if structured_required else None
    usage = response.usage
    creation = getattr(usage, "cache_creation", None)
    raw: dict[str, Any] = response.to_dict(mode="json")
    return LLMReply(
        text=text,
        tool_calls=calls,
        structured=structured,
        tokens_in=usage.input_tokens,  # the uncached remainder
        tokens_cache_write=getattr(usage, "cache_creation_input_tokens", None) or 0,
        tokens_cache_write_1h=(getattr(creation, "ephemeral_1h_input_tokens", None) or 0) if creation else 0,
        tokens_cache_read=getattr(usage, "cache_read_input_tokens", None) or 0,
        tokens_out=usage.output_tokens,  # includes thinking tokens
        latency_ms=0,
        stop_reason=stop_reason,
        raw=raw,
        provider_state={
            "provider": PROVIDER,
            "model": model,  # the configured id; the response's own id is in `raw["model"]`
            "content": raw["content"],
        },
    )


# ---------------------------------------------------------------------- errors


def is_retryable(exc: Exception) -> bool:
    if isinstance(exc, anthropic.APIConnectionError):  # includes APITimeoutError
        return True
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code in _RETRYABLE_STATUS or exc.status_code >= 500
    return False


def is_overload(exc: Exception) -> bool:
    """Overload class (shared retry schedule, `_common`): HTTP 529 / 503 or `overloaded_error`."""
    if not isinstance(exc, anthropic.APIStatusError):
        return False
    if exc.status_code in OVERLOAD_STATUS:
        return True
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error", body)
    return isinstance(error, dict) and error.get("type") == "overloaded_error"


def describe_error(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    message = getattr(exc, "message", None) or str(exc)
    return f"{type(exc).__name__}" + (f" (HTTP {status})" if status else "") + f": {message}"
