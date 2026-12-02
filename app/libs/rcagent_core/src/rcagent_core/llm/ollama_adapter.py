"""Local open model through Ollama (`POST {host}/api/chat`, plain httpx).

Placeholder until ADR-002 (Ollama host and model) is decided: the constructor never raises, so a
run matrix that includes the `ollama` configuration can be planned; `complete` raises
`LLMUnavailable` while the host env var (`cfg.host_env`, `OLLAMA_HOST`) is unset/empty or the
model is `PLACEHOLDER`.

Request: `model`, `messages` (system first), `tools` (OpenAI-style function specs),
`stream: false`, `options: {temperature, num_predict: max_tokens, **cfg.options}` (e.g. `num_ctx`;
`keep_alive` from cfg.options goes to the top level of the request, `timeout_s` sets the HTTP
timeout of the call instead of the shared TIMEOUT_S), and on the final turn
`format: <JSON schema>` (Ollama structured outputs) with the tools still listed. Tokens come from
`prompt_eval_count` / `eval_count`; the cost is 0 (prices in `llms.yaml` are 0). Tool calls
without an id get a generated one (`ollama-<hex>`); tool results go back as role `tool` messages
with `tool_name` (an error result as `{"error": ...}`). The native assistant message is returned in
`LLMReply.provider_state` and replayed verbatim when the agent sends the turn back.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Mapping
from typing import Any

import httpx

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

PROVIDER = "ollama"
PLACEHOLDER_MODEL = "PLACEHOLDER"
DEFAULT_HOST_ENV = "OLLAMA_HOST"
_RETRYABLE_STATUS = {408, 429}


class OllamaAdapter:
    """`LLMAdapter` over the Ollama chat API (see the module docstring)."""

    def __init__(self, cfg: LLMConfig, env: Mapping[str, str], *, client: httpx.Client | None = None) -> None:
        self.config = cfg
        self.host_env = cfg.host_env or DEFAULT_HOST_ENV
        self.host = (env.get(self.host_env) or "").strip().rstrip("/")
        self._client = client
        self.retry_delays: tuple[float, ...] = RETRY_DELAYS_S
        self.overload_delays: tuple[float, ...] = OVERLOAD_RETRY_DELAYS_S
        self.sleep = time.sleep

    @property
    def configured(self) -> bool:
        return bool(self.host) and self.config.model != PLACEHOLDER_MODEL

    def build_request(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        output_schema: dict[str, Any] | None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system},
                *map_messages(messages, self.config.model),
            ],
            "stream": False,
            "options": {"num_predict": self.config.max_tokens},
        }
        if self.config.temperature is not None:
            body["options"]["temperature"] = self.config.temperature
        extra = dict(self.config.options)
        extra.pop("timeout_s", None)  # client setting, not a model option
        if "keep_alive" in extra:
            body["keep_alive"] = extra.pop("keep_alive")
        body["options"].update(extra)
        if tools:
            body["tools"] = [map_tool(t) for t in tools]
        if output_schema is not None:
            body["format"] = output_schema
        return body

    def complete(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        output_schema: dict[str, Any] | None,
    ) -> LLMReply:
        if not self.configured:
            raise LLMUnavailable(
                "Ollama host/model not configured (ADR-002); set OLLAMA_HOST and "
                "configs/llms.yaml providers.ollama.model"
            )
        if self._client is None:
            self._client = httpx.Client(timeout=float(self.config.options.get("timeout_s", TIMEOUT_S)))
        client = self._client
        body = self.build_request(system, messages, tools, output_schema)
        url = f"{self.host}/api/chat"

        def call() -> dict[str, Any]:
            resp = client.post(url, json=body)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise LLMError("ollama: response is not a JSON object")
            return data

        attempted = call_with_retries(
            call,
            provider=PROVIDER,
            is_retryable=is_retryable,
            is_overload=is_overload,
            describe=describe_error,
            delays=self.retry_delays,
            overload_delays=self.overload_delays,
            sleep=self.sleep,
        )
        reply = parse_response(attempted.value, self.config.model, output_schema is not None)
        return finalize(
            reply,
            attempted,
            request={k: v for k, v in body.items() if k not in ("messages", "tools")},
            structured_required=output_schema is not None,
        )


def map_tool(tool: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {"name": tool.name, "description": tool.description, "parameters": tool.input_schema},
    }


def map_messages(messages: list[Message], model: str) -> list[dict[str, Any]]:
    names: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "assistant":
            names.update({tu.id: tu.name for tu in msg.tool_uses})
            state = native_state(msg.provider_state, PROVIDER, model)
            if state and isinstance(state.get("message"), dict):
                out.append(dict(state["message"]))  # native message, replayed verbatim
                continue
            item: dict[str, Any] = {"role": "assistant", "content": msg.content}
            if msg.tool_uses:
                item["tool_calls"] = [
                    {"function": {"name": tu.name, "arguments": tu.args}} for tu in msg.tool_uses
                ]
            out.append(item)
        elif msg.role == "tool":
            content = msg.content
            if msg.is_error:
                content = json.dumps({"error": tool_result_value(msg.content)})
            out.append(
                {"role": "tool", "content": content, "tool_name": names.get(msg.tool_use_id or "", "")}
            )
        else:
            out.append({"role": "user", "content": msg.content})
    return out


def parse_response(data: dict[str, Any], model: str, structured_required: bool) -> LLMReply:
    """The reply of one response; `latency_ms`, `_request` and the structure check: `finalize`."""
    message = data.get("message") or {}
    text = str(message.get("content") or "")
    calls: list[ToolUse] = []
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        args = fn.get("arguments") or {}
        if isinstance(args, str):
            args = parse_json_object(args) or {}
        call_id = call.get("id") or f"ollama-{uuid.uuid4().hex[:12]}"
        calls.append(ToolUse(id=str(call_id), name=str(fn.get("name") or ""), args=dict(args)))
    done_reason = str(data.get("done_reason") or "unknown")
    if done_reason in ("stop", "unknown"):
        stop_reason = "tool_use" if calls else "end_turn"
    else:  # a truncated turn surfaces its reason even if it contains a tool call
        stop_reason = {"length": "max_tokens"}.get(done_reason, done_reason)
    structured = parse_json_object(text) if structured_required else None
    return LLMReply(
        text=text,
        tool_calls=calls,
        structured=structured,
        tokens_in=int(data.get("prompt_eval_count") or 0),
        tokens_out=int(data.get("eval_count") or 0),
        latency_ms=0,
        stop_reason=stop_reason,
        raw=data,
        provider_state={"provider": PROVIDER, "model": model, "message": message},
    )


def is_retryable(exc: Exception) -> bool:
    if isinstance(exc, httpx.TransportError):  # timeouts, connection and protocol errors
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code in _RETRYABLE_STATUS or code >= 500
    return False


def is_overload(exc: Exception) -> bool:
    """Overload class (shared retry schedule, `_common`): HTTP 503 (server busy) / 529."""
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in OVERLOAD_STATUS


def describe_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTPStatusError (HTTP {exc.response.status_code}): {exc.response.text[:200]}"
    return f"{type(exc).__name__}: {exc}"
