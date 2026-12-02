"""Anthropic, Gemini and Ollama adapters against mocked SDK clients / httpx (no real API calls)."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
import yaml
from anthropic.types import Message as AnthropicMessage
from google.genai import errors as genai_errors
from google.genai import types

from rcagent_core.llm import (
    LLMConfig,
    LLMError,
    LLMUnavailable,
    Message,
    StructuredOutputError,
    ToolSpec,
    ToolUse,
    cost_usd,
    gemini_adapter,
    load_llms,
    make_adapter,
    reply_cost_usd,
)
from rcagent_core.llm._common import OVERLOAD_RETRY_DELAYS_S, Attempted, call_with_retries
from rcagent_core.llm.anthropic_adapter import AnthropicAdapter, mark_last_block
from rcagent_core.llm.anthropic_adapter import is_overload as anthropic_is_overload
from rcagent_core.llm.gemini_adapter import (
    SKIP_SIGNATURE,
    GeminiAdapter,
    MinIntervalLimiter,
    limiter_for,
    quota_error,
    sanitize_schema,
)
from rcagent_core.llm.gemini_adapter import is_overload as gemini_is_overload
from rcagent_core.llm.gemini_adapter import map_messages as gemini_map_messages
from rcagent_core.llm.ollama_adapter import OllamaAdapter
from rcagent_core.llm.ollama_adapter import is_overload as ollama_is_overload
from rcagent_core.schemas import Decision, decision_output_schema

FIXTURES = Path(__file__).parent / "fixtures" / "llm"
APP_DIR = Path(__file__).resolve().parents[3]
LLMS = load_llms(APP_DIR / "configs" / "llms.yaml")
DECISION_SCHEMA = decision_output_schema()
NO_OVERLOAD_WAIT = (0.0,) * 5

TOOL = ToolSpec(
    name="get_pod_status",
    description="Pod status of a service.",
    input_schema={
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Args",
        "type": "object",
        "properties": {"service": {"type": "string", "title": "Service", "default": ""}},
        "required": ["service"],
        "additionalProperties": False,
    },
)

CONVERSATION = [
    Message(role="user", content="Incident: p99 of frontend is up. Candidates: cartservice."),
    Message(
        role="assistant",
        content="Checking.",
        tool_uses=[
            ToolUse(id="t1", name="get_pod_status", args={"service": "cartservice"}),
            ToolUse(id="t2", name="get_service_metrics", args={"service": "cartservice"}),
        ],
    ),
    Message(role="tool", tool_use_id="t1", content='{"restarts": 3}'),
    Message(role="tool", tool_use_id="t2", content="prometheus timeout", is_error=True),
    Message(role="user", content="Decide now."),
]


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())  # type: ignore[no-any-return]


def _cfg(name: str) -> LLMConfig:
    return LLMS.providers[name]


@pytest.fixture(autouse=True)
def _no_rate_limit_sleep(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Adapters built in tests get a per-adapter limiter that never sleeps (the real one is
    process-wide and would space the mocked calls by 60 / rpm seconds)."""
    monkeypatch.setattr(
        gemini_adapter,
        "limiter_for",
        lambda model, rpm: MinIntervalLimiter(60.0 / rpm, sleep=lambda s: None) if rpm else None,
    )
    yield


# ---------------------------------------------------------------------- fakes


class _Seq:
    """Returns/raises the queued items in order and records the kwargs of every call."""

    def __init__(self, *items: Any) -> None:
        self.items = list(items)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _AnthropicClient:
    def __init__(self, *items: Any) -> None:
        self.create = _Seq(*items)
        self.messages = self


class _GeminiClient:
    def __init__(self, *items: Any) -> None:
        self.generate_content = _Seq(*items)
        self.models = self


def _a_msg(name: str) -> AnthropicMessage:
    return AnthropicMessage.model_validate(_fixture(name))


def _g_resp(name: str) -> types.GenerateContentResponse:
    return types.GenerateContentResponse.model_validate_json((FIXTURES / name).read_text())


def _a_status_error(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("boom", response=httpx2.Response(status, request=request), body=None)


def _anthropic(*items: Any) -> tuple[AnthropicAdapter, _AnthropicClient]:
    client = _AnthropicClient(*items)
    adapter = AnthropicAdapter(_cfg("claude"), {}, client=client)
    adapter.retry_delays = (0.0, 0.0)
    adapter.overload_delays = NO_OVERLOAD_WAIT
    return adapter, client


def _gemini(*items: Any) -> tuple[GeminiAdapter, _GeminiClient]:
    client = _GeminiClient(*items)
    adapter = GeminiAdapter(_cfg("gemini"), {}, client=client)
    adapter.retry_delays = (0.0, 0.0)
    adapter.overload_delays = NO_OVERLOAD_WAIT
    return adapter, client


# ---------------------------------------------------------------------- missing keys / factory


def test_missing_keys_raise_unavailable_naming_the_env_var() -> None:
    with pytest.raises(LLMUnavailable, match="ANTHROPIC_API_KEY"):
        make_adapter("claude", LLMS, {})
    with pytest.raises(LLMUnavailable, match="GOOGLE_API_KEY"):
        make_adapter("gemini", LLMS, {"GOOGLE_API_KEY": ""})


def test_make_adapter_builds_real_adapters_with_keys() -> None:
    assert isinstance(make_adapter("claude", LLMS, {"ANTHROPIC_API_KEY": "sk-test"}), AnthropicAdapter)
    assert isinstance(make_adapter("gemini", LLMS, {"GOOGLE_API_KEY": "g-test"}), GeminiAdapter)
    assert isinstance(make_adapter("ollama", LLMS, {}), OllamaAdapter)  # never raises at build time


# ---------------------------------------------------------------------- anthropic


def test_anthropic_message_and_tool_mapping() -> None:
    adapter, _ = _anthropic()
    params = adapter.build_request("sys", CONVERSATION, [TOOL], None)
    assert params["model"] == "claude-sonnet-5-5"
    assert params["max_tokens"] == 8000
    assert "temperature" not in params  # rejected by claude-sonnet-5-5
    assert params["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert params["output_config"] == {"effort": "low"}
    assert "tool_choice" not in params
    assert params["tools"] == [
        {
            "name": "get_pod_status",
            "description": "Pod status of a service.",
            "input_schema": TOOL.input_schema,
            "cache_control": {"type": "ephemeral", "ttl": "5m"},  # breakpoint 1: tool definitions
        }
    ]
    # breakpoint 2: the system prompt as one cached text block
    assert params["system"] == [
        {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral", "ttl": "5m"}}
    ]
    msgs = params["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert msgs[1]["content"] == [
        {"type": "text", "text": "Checking."},
        {"type": "tool_use", "id": "t1", "name": "get_pod_status", "input": {"service": "cartservice"}},
        {"type": "tool_use", "id": "t2", "name": "get_service_metrics", "input": {"service": "cartservice"}},
    ]
    # both tool results and the follow-up text merge into one user turn, results first
    assert msgs[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "t1", "content": '{"restarts": 3}'},
        {"type": "tool_result", "tool_use_id": "t2", "content": "prometheus timeout", "is_error": True},
        # breakpoint 3: the last block of the last message (investigation turns)
        {"type": "text", "text": "Decide now.", "cache_control": {"type": "ephemeral", "ttl": "5m"}},
    ]


def test_anthropic_tool_use_reply_and_thinking_replay() -> None:
    adapter, client = _anthropic(_a_msg("anthropic_tool_use.json"), _a_msg("anthropic_structured.json"))
    history = [Message(role="user", content="Incident.")]
    reply = adapter.complete("sys", history, [TOOL], None)
    assert reply.text == "Checking pods of cartservice."
    assert reply.tool_calls == [
        ToolUse(id="toolu_01A", name="get_pod_status", args={"service": "cartservice"})
    ]
    assert reply.stop_reason == "tool_use"
    assert (reply.tokens_in, reply.tokens_out) == (812, 64)
    assert reply.structured is None
    assert reply.raw is not None
    assert reply.raw["content"][0]["type"] == "thinking"
    assert reply.raw["_request"] == {
        "model": "claude-sonnet-5-5",
        "max_tokens": 8000,
        "thinking": {"type": "adaptive", "display": "summarized"},
        "output_config": {"effort": "low"},
        "_cache_breakpoints": {"tools": "5m", "system": "5m", "messages": "5m"},
    }  # exactly what was sent besides system/tools/messages (+ the cache markers); no temperature
    assert reply.raw["_attempts"] == 1
    assert "_request_id" in reply.raw
    json.dumps(reply.raw)  # JSON-serialisable
    assert reply.provider_state is not None
    assert reply.provider_state["provider"] == "anthropic"

    # The agent appends the assistant turn (with provider_state, round-tripped through a JSON
    # transcript as on resume) and the tool result; the signed thinking block is replayed.
    state = json.loads(json.dumps(reply.provider_state))
    history += [
        Message(role="assistant", content=reply.text, tool_uses=reply.tool_calls, provider_state=state),
        Message(role="tool", tool_use_id="toolu_01A", content='{"ready": false}'),
    ]
    final = adapter.complete("sys", history, [TOOL], DECISION_SCHEMA)
    sent = client.create.calls[1]
    assistant = sent["messages"][1]["content"]
    assert assistant[0] == {
        "type": "thinking",
        "thinking": "",
        "signature": "EqQBCkYIBxgCKkDfixture-signature",
    }
    assert assistant[2]["type"] == "tool_use"
    assert sent["tools"] == client.create.calls[0]["tools"]  # same tool set on every call
    assert sent["tool_choice"] == {"type": "none"}
    # final turn: only the tool definitions (their cache survives the format change)
    assert all("cache_control" not in b for m in sent["messages"] for b in m["content"])
    assert sent["system"] == "sys"
    assert sent["tools"][-1]["cache_control"] == {"type": "ephemeral", "ttl": "5m"}
    assert final.raw is not None
    assert final.raw["_request"]["_cache_breakpoints"] == {"tools": "5m", "system": None, "messages": None}
    fmt = sent["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"] == DECISION_SCHEMA  # transform_schema is a no-op on the shared schema
    assert final.structured is not None
    assert Decision.model_validate(final.structured).target == "cartservice"
    assert final.stop_reason == "end_turn"


def test_anthropic_structured_output_missing_raises() -> None:
    adapter, _ = _anthropic(_a_msg("anthropic_tool_use.json"))
    with pytest.raises(StructuredOutputError, match="anthropic: no structured output") as info:
        adapter.complete("sys", [Message(role="user", content="x")], [TOOL], DECISION_SCHEMA)
    assert info.value.stop_reason == "tool_use"
    assert (info.value.reply.tokens_in, info.value.reply.tokens_out) == (812, 64)


def test_anthropic_retries_retryable_then_succeeds() -> None:
    adapter, client = _anthropic(
        _a_status_error(anthropic.RateLimitError, 429),
        anthropic.APITimeoutError(request=httpx2.Request("POST", "https://api.anthropic.com")),
        _a_msg("anthropic_tool_use.json"),
    )
    slept: list[float] = []
    adapter.sleep = slept.append
    adapter.retry_delays = (1.0, 2.0)
    reply = adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert reply.stop_reason == "tool_use"
    assert len(client.create.calls) == 3
    assert slept == [1.0, 2.0]
    assert reply.latency_ms >= 0


def test_anthropic_gives_up_after_three_attempts_on_other_transient_errors() -> None:
    adapter, client = _anthropic(*[_a_status_error(anthropic.InternalServerError, 500) for _ in range(3)])
    with pytest.raises(LLMError, match=r"failed after 3 attempts: InternalServerError \(HTTP 500\)"):
        adapter.complete("sys", [Message(role="user", content="x")], [], None)
    assert len(client.create.calls) == 3


def test_anthropic_overload_gets_six_attempts_with_long_backoff() -> None:
    adapter, client = _anthropic(*[_a_status_error(anthropic.OverloadedError, 529) for _ in range(6)])
    slept: list[float] = []
    adapter.sleep = slept.append
    adapter.overload_delays = OVERLOAD_RETRY_DELAYS_S
    with pytest.raises(LLMError, match=r"failed after 6 attempts: OverloadedError \(HTTP 529\)"):
        adapter.complete("sys", [Message(role="user", content="x")], [], None)
    assert len(client.create.calls) == 6
    assert slept == [2.0, 4.0, 8.0, 16.0, 30.0]
    assert sum(slept) <= 60.0


def test_overload_classification_of_all_providers() -> None:
    assert anthropic_is_overload(_a_status_error(anthropic.OverloadedError, 529))
    assert anthropic_is_overload(_a_status_error(anthropic.InternalServerError, 503))
    typed = anthropic.APIStatusError(
        "boom",
        response=httpx2.Response(500, request=httpx2.Request("POST", "https://api.anthropic.com")),
        body={"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
    )
    assert anthropic_is_overload(typed)
    assert not anthropic_is_overload(_a_status_error(anthropic.InternalServerError, 500))
    assert not anthropic_is_overload(_a_status_error(anthropic.RateLimitError, 429))
    unavailable = genai_errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE"}})
    assert gemini_is_overload(unavailable)
    assert gemini_is_overload(
        genai_errors.ServerError(504, {"error": {"code": 504, "status": "DEADLINE_EXCEEDED"}})
    )
    assert not gemini_is_overload(
        genai_errors.ServerError(500, {"error": {"code": 500, "status": "INTERNAL"}})
    )
    assert not gemini_is_overload(httpx.ReadTimeout("slow"))
    request = httpx.Request("POST", "http://gpu:11434/api/chat")
    busy = httpx.HTTPStatusError("busy", request=request, response=httpx.Response(503, request=request))
    failed = httpx.HTTPStatusError("boom", request=request, response=httpx.Response(500, request=request))
    assert ollama_is_overload(busy) and not ollama_is_overload(failed)


def test_overload_retry_records_backoff_and_errors_in_raw() -> None:
    unavailable = genai_errors.ServerError(
        503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}}
    )
    adapter, client = _gemini(unavailable, unavailable, unavailable, _g_resp("gemini_function_call.json"))
    slept: list[float] = []
    adapter.sleep = slept.append
    adapter.overload_delays = OVERLOAD_RETRY_DELAYS_S
    reply = adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert len(client.generate_content.calls) == 4
    assert slept == [2.0, 4.0, 8.0]
    assert reply.raw is not None
    assert reply.raw["_attempts"] == 4
    assert reply.raw["_backoff_s"] == 14.0
    assert len(reply.raw["_retried"]) == 3 and "HTTP 503 UNAVAILABLE" in reply.raw["_retried"][0]
    assert reply.latency_ms < 1000  # the last attempt only, not the backoff


def test_mixed_errors_keep_the_transient_attempt_cap() -> None:
    """The schedule follows the failed attempt's error class and is indexed by the attempt number:
    a non-overload error after the third attempt is final, overload continues up to six."""
    calls: list[int] = []

    def flaky(errors: list[Exception]) -> Any:
        def call() -> str:
            calls.append(1)
            if errors:
                raise errors.pop(0)
            return "ok"

        return call

    def run(errors: list[Exception]) -> Attempted[str]:
        calls.clear()
        return call_with_retries(
            flaky(errors),
            provider="p",
            is_retryable=lambda e: isinstance(e, TimeoutError),
            is_overload=lambda e: isinstance(e, ConnectionRefusedError),
            describe=lambda e: type(e).__name__,
            sleep=lambda s: None,
        )

    with pytest.raises(LLMError, match="failed after 4 attempts: TimeoutError"):
        run([ConnectionRefusedError(), ConnectionRefusedError(), ConnectionRefusedError(), TimeoutError()])
    assert len(calls) == 4
    done = run([TimeoutError(), ConnectionRefusedError(), ConnectionRefusedError(), ConnectionRefusedError()])
    assert done.attempts == 5 and done.backoff_s == 1.0 + 4.0 + 8.0 + 16.0
    assert done.retried == ("TimeoutError",) + ("ConnectionRefusedError",) * 3
    with pytest.raises(LLMError, match="non-retryable error: ValueError"):
        run([ValueError()])
    assert len(calls) == 1


def test_anthropic_non_retryable_error_is_llm_error_without_secret() -> None:
    client = _AnthropicClient(_a_status_error(anthropic.BadRequestError, 400))
    adapter = AnthropicAdapter(_cfg("claude"), {"ANTHROPIC_API_KEY": "boom"}, client=client)
    with pytest.raises(LLMError, match="non-retryable error: BadRequestError") as info:
        adapter.complete("sys", [Message(role="user", content="x")], [], None)
    assert "boom" not in str(info.value)  # the key value is redacted wherever it appears
    assert len(client.create.calls) == 1


# ---------------------------------------------------------------------- gemini


def test_gemini_sanitize_schema() -> None:
    schema = {
        "$schema": "x",
        "title": "Decision",
        "type": "object",
        "properties": {
            "title": {"type": "string", "title": "Title", "default": ""},  # a property named "title"
            "items": {"type": "array", "items": {"type": "string", "examples": ["a"]}},
            "action": {"anyOf": [{"enum": ["a"], "type": "string", "title": "A"}, {"type": "null"}]},
        },
        "$defs": {"Sub": {"title": "Sub", "type": "object", "properties": {}}},
        "required": ["title"],
        "additionalProperties": False,
    }
    assert sanitize_schema(schema) == {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "items": {"type": "array", "items": {"type": "string"}},
            "action": {"anyOf": [{"enum": ["a"], "type": "string"}, {"type": "null"}]},
        },
        "$defs": {"Sub": {"type": "object", "properties": {}}},
        "required": ["title"],
        "additionalProperties": False,
    }
    assert schema["title"] == "Decision"  # input not mutated


def test_gemini_message_and_tool_mapping() -> None:
    adapter, _ = _gemini()
    contents = gemini_map_messages(CONVERSATION, "gemini-3.8-flash")
    assert [c.role for c in contents] == ["user", "model", "user"]
    model_parts = contents[1].parts or []
    assert model_parts[0].text == "Checking."
    assert model_parts[1].function_call is not None
    assert model_parts[1].function_call.name == "get_pod_status"
    assert model_parts[1].function_call.id == "t1"
    assert model_parts[1].thought_signature == SKIP_SIGNATURE  # hand-built turn
    assert model_parts[2].thought_signature is None
    user_parts = contents[2].parts or []
    assert user_parts[0].function_response is not None
    assert user_parts[0].function_response.name == "get_pod_status"
    assert user_parts[0].function_response.response == {"output": {"restarts": 3}}
    assert user_parts[1].function_response is not None
    assert user_parts[1].function_response.name == "get_service_metrics"
    assert user_parts[1].function_response.response == {"error": "prometheus timeout"}
    assert user_parts[2].text == "Decide now."

    config = adapter.build_config("sys", [TOOL], None)
    assert config.temperature is None  # provider default (llms.yaml)
    assert config.max_output_tokens == 8000
    assert config.thinking_config is not None
    assert config.thinking_config.thinking_level == types.ThinkingLevel.LOW
    assert config.response_json_schema is None
    assert config.tools is not None
    decl = (config.tools[0].function_declarations or [])[0]
    assert decl.name == "get_pod_status"
    assert decl.parameters_json_schema == {
        "type": "object",
        "properties": {"service": {"type": "string"}},
        "required": ["service"],
        "additionalProperties": False,
    }


def test_gemini_function_call_reply_and_signature_replay() -> None:
    adapter, client = _gemini(_g_resp("gemini_function_call.json"), _g_resp("gemini_structured.json"))
    history = [Message(role="user", content="Incident.")]
    reply = adapter.complete("sys", history, [TOOL], None)
    assert reply.text == "Checking pods of cartservice."
    assert len(reply.tool_calls) == 1
    call = reply.tool_calls[0]
    assert call.name == "get_pod_status"
    assert call.args == {"service": "cartservice"}
    assert call.id.startswith("gemini-")  # the API gave no id
    assert reply.stop_reason == "tool_use"
    assert (reply.tokens_in, reply.tokens_out) == (700, 65)  # thoughts counted as output
    assert reply.raw is not None
    json.dumps(reply.raw)

    assert reply.provider_state is not None
    state = json.loads(json.dumps(reply.provider_state))  # stored transcript, then resume
    history += [
        Message(role="assistant", content=reply.text, tool_uses=reply.tool_calls, provider_state=state),
        Message(role="tool", tool_use_id=call.id, content='{"ready": false}'),
    ]
    final = adapter.complete("sys", history, [TOOL], DECISION_SCHEMA)
    sent = client.generate_content.calls[1]
    model_turn = sent["contents"][1]
    fc_part = (model_turn.parts or [])[1]
    assert fc_part.thought_signature == b"fixture-signature"  # replayed verbatim
    response_part = (sent["contents"][2].parts or [])[0]
    assert response_part.function_response.id is None  # generated id never sent
    assert response_part.function_response.name == "get_pod_status"
    config = sent["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == DECISION_SCHEMA  # sanitize is a no-op on it
    assert config.tool_config.function_calling_config.mode == types.FunctionCallingConfigMode.NONE
    assert final.structured is not None
    assert Decision.model_validate(final.structured).action == "scale_up"
    assert final.stop_reason == "end_turn"
    assert (final.tokens_in, final.tokens_out) == (900, 72)


def test_gemini_structured_output_missing_raises() -> None:
    adapter, _ = _gemini(_g_resp("gemini_function_call.json"))
    with pytest.raises(StructuredOutputError, match="google: no structured output") as info:
        adapter.complete("sys", [Message(role="user", content="x")], [TOOL], DECISION_SCHEMA)
    assert info.value.reply.tokens_out == 65


def test_gemini_retry_then_success_and_non_retryable() -> None:
    unavailable = genai_errors.ServerError(
        503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}}
    )
    adapter, client = _gemini(unavailable, httpx.ReadTimeout("slow"), _g_resp("gemini_function_call.json"))
    reply = adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert reply.stop_reason == "tool_use"
    assert len(client.generate_content.calls) == 3

    bad = genai_errors.ClientError(
        400, {"error": {"code": 400, "message": "bad schema", "status": "INVALID_ARGUMENT"}}
    )
    adapter, client = _gemini(bad)
    with pytest.raises(LLMError, match=r"non-retryable error: ClientError \(HTTP 400 INVALID_ARGUMENT\)"):
        adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert len(client.generate_content.calls) == 1


# ---------------------------------------------------------------------- ollama


def test_ollama_placeholder_raises_from_complete_only() -> None:
    placeholder = _cfg("ollama").model_copy(update={"model": "PLACEHOLDER"})
    adapter = OllamaAdapter(placeholder, {"OLLAMA_HOST": "http://gpu:11434"})
    with pytest.raises(LLMUnavailable, match=r"ADR-002.*OLLAMA_HOST"):
        adapter.complete("sys", [Message(role="user", content="x")], [], None)
    cfg = _cfg("ollama").model_copy(update={"model": "qwen3:14b"})
    with pytest.raises(LLMUnavailable, match="not configured"):
        OllamaAdapter(cfg, {"OLLAMA_HOST": " "}).complete("sys", [], [], None)


def test_ollama_configured_path() -> None:
    bodies: list[dict[str, Any]] = []
    queue: list[httpx.Response] = [
        httpx.Response(503, text="loading model"),
        httpx.Response(200, json=_fixture("ollama_chat.json")),
        httpx.Response(200, json=_fixture("ollama_structured.json")),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "http://gpu:11434/api/chat"
        bodies.append(json.loads(request.content))
        return queue.pop(0)

    cfg = _cfg("ollama").model_copy(update={"model": "qwen3:14b"})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = OllamaAdapter(cfg, {"OLLAMA_HOST": "http://gpu:11434/"}, client=client)
    adapter.retry_delays = (0.0, 0.0)
    adapter.overload_delays = NO_OVERLOAD_WAIT

    reply = adapter.complete("sys", CONVERSATION, [TOOL], None)
    assert len(bodies) == 2  # 503 retried (overload schedule)
    body = bodies[1]
    assert body["model"] == "qwen3:14b"
    assert body["stream"] is False
    assert body["options"] == {"temperature": 0, "num_predict": 4000, "num_ctx": 20480}  # no timeout_s
    assert body["keep_alive"] == -1  # top level, not an Ollama model option
    assert "format" not in body
    assert body["tools"][0] == {
        "type": "function",
        "function": {
            "name": "get_pod_status",
            "description": "Pod status of a service.",
            "parameters": TOOL.input_schema,
        },
    }
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["messages"][2]["tool_calls"][0] == {
        "function": {"name": "get_pod_status", "arguments": {"service": "cartservice"}}
    }
    assert body["messages"][3] == {
        "role": "tool",
        "content": '{"restarts": 3}',
        "tool_name": "get_pod_status",
    }
    assert json.loads(body["messages"][4]["content"]) == {"error": "prometheus timeout"}
    assert body["messages"][4]["tool_name"] == "get_service_metrics"
    assert reply.stop_reason == "tool_use"
    assert reply.tool_calls[0].name == "get_pod_status"
    assert reply.tool_calls[0].id.startswith("ollama-")
    assert (reply.tokens_in, reply.tokens_out) == (650, 22)

    assert reply.provider_state is not None
    resumed = [
        *CONVERSATION[:1],
        Message(role="assistant", tool_uses=reply.tool_calls, provider_state=reply.provider_state),
    ]
    final = adapter.complete("sys", resumed, [TOOL], DECISION_SCHEMA)
    assert bodies[2]["messages"][2] == _fixture("ollama_chat.json")["message"]  # replayed verbatim
    assert bodies[2]["format"] == DECISION_SCHEMA
    assert final.structured is not None
    assert final.structured["target"] == "cartservice"
    assert final.stop_reason == "end_turn"


def test_ollama_non_retryable_error() -> None:
    cfg = _cfg("ollama").model_copy(update={"model": "qwen3:14b"})
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(404, text="model not found"))
    )
    adapter = OllamaAdapter(cfg, {"OLLAMA_HOST": "http://gpu:11434"}, client=client)
    with pytest.raises(LLMError, match=r"non-retryable error: HTTPStatusError \(HTTP 404\)"):
        adapter.complete("sys", [Message(role="user", content="x")], [], None)


def test_options_and_temperature_drive_the_request() -> None:
    claude = _cfg("claude").model_copy(update={"temperature": 0.0, "options": {}})
    params = AnthropicAdapter(claude, {}, client=_AnthropicClient()).build_request("s", [], [], None)
    assert params["temperature"] == 0.0
    assert "thinking" not in params
    assert "output_config" not in params

    gemini = _cfg("gemini").model_copy(update={"temperature": None, "options": {"thinking_level": "HIGH"}})
    config = GeminiAdapter(gemini, {}, client=_GeminiClient()).build_config("s", [], None)
    assert config.temperature is None
    assert config.thinking_config is not None
    assert config.thinking_config.thinking_level == types.ThinkingLevel.HIGH
    assert config.tools is None


def test_provider_state_of_another_provider_is_ignored() -> None:
    foreign = Message(
        role="assistant", content="hi", provider_state={"provider": "google", "content": {"parts": []}}
    )
    adapter, _ = _anthropic()
    params = adapter.build_request("s", [Message(role="user", content="x"), foreign], [], None)
    assert params["messages"][1]["content"] == [{"type": "text", "text": "hi"}]


# ---------------------------------------------------------------------- review follow-ups


def _a_raw(content: list[dict[str, Any]], stop: str, **usage: int) -> AnthropicMessage:
    return AnthropicMessage.model_validate(
        {
            "id": "msg_x",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-5",
            "content": content,
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 50} | usage,
        }
    )


def _g_raw(
    parts: list[dict[str, Any]] | None, finish: str | None, **extra: Any
) -> types.GenerateContentResponse:
    candidate: dict[str, Any] = {"index": 0}
    if parts is not None:
        candidate["content"] = {"role": "model", "parts": parts}
    if finish is not None:
        candidate["finishReason"] = finish
    body: dict[str, Any] = {
        "candidates": [candidate],
        "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 7, "thoughtsTokenCount": 5},
    } | extra
    return types.GenerateContentResponse.model_validate_json(json.dumps(body))


@pytest.mark.parametrize(
    ("content", "stop"),
    [
        (
            [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": '{"targ'}],
            "max_tokens",
        ),
        ([], "refusal"),
    ],
)
def test_anthropic_failed_structured_turn_keeps_usage(content: list[dict[str, Any]], stop: str) -> None:
    adapter, _ = _anthropic(_a_raw(content, stop))
    with pytest.raises(StructuredOutputError) as info:
        adapter.complete("sys", [Message(role="user", content="x")], [], DECISION_SCHEMA)
    err = info.value
    assert isinstance(err, LLMError)
    assert err.stop_reason == stop
    assert (err.reply.tokens_in, err.reply.tokens_out) == (100, 50)
    assert err.reply.raw is not None
    assert err.reply.raw["_attempts"] == 1
    assert err.reply.raw["_request"]["output_config"]["format"]["schema"] == DECISION_SCHEMA


def test_gemini_refusal_and_truncated_structured_turns_keep_usage() -> None:
    adapter, _ = _gemini(
        _g_raw(None, "SAFETY"),
        _g_raw([{"text": '{"target": "cart'}], "MAX_TOKENS"),
    )
    for expected in ("refusal", "max_tokens"):
        with pytest.raises(StructuredOutputError) as info:
            adapter.complete("sys", [Message(role="user", content="x")], [], DECISION_SCHEMA)
        assert info.value.stop_reason == expected
        assert (info.value.reply.tokens_in, info.value.reply.tokens_out) == (300, 12)


def test_gemini_max_tokens_with_function_call_is_not_tool_use() -> None:
    fc = {"functionCall": {"name": "get_pod_status", "args": {"service": "cartservice"}}}
    adapter, _ = _gemini(_g_raw([fc], "MAX_TOKENS"), _g_raw([fc], "MALFORMED_FUNCTION_CALL"))
    reply = adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert reply.stop_reason == "max_tokens"
    assert reply.tool_calls[0].name == "get_pod_status"  # still visible to the caller
    assert adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None).stop_reason == (
        "malformed_function_call"
    )


def test_ollama_truncated_tool_call_is_not_tool_use() -> None:
    data = _fixture("ollama_chat.json") | {"done_reason": "length"}
    cfg = _cfg("ollama").model_copy(update={"model": "qwen3:14b"})
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=data)))
    reply = OllamaAdapter(cfg, {"OLLAMA_HOST": "http://gpu:11434"}, client=client).complete(
        "sys", [Message(role="user", content="x")], [TOOL], None
    )
    assert reply.stop_reason == "max_tokens"


def test_anthropic_cache_usage_is_recorded_separately_and_priced() -> None:
    usage = _a_raw(
        [{"type": "text", "text": "ok"}],
        "end_turn",
        cache_creation_input_tokens=400,
        cache_read_input_tokens=1000,
    )
    body = usage.to_dict(mode="json")
    body["usage"]["cache_creation"] = {"ephemeral_5m_input_tokens": 100, "ephemeral_1h_input_tokens": 300}
    adapter, _ = _anthropic(AnthropicMessage.model_validate(body))
    reply = adapter.complete("sys", [Message(role="user", content="x")], [], None)
    assert (reply.tokens_in, reply.tokens_out) == (100, 50)  # tokens_in = uncached remainder
    assert (reply.tokens_cache_write, reply.tokens_cache_write_1h, reply.tokens_cache_read) == (
        400,
        300,
        1000,
    )
    assert reply.tokens_in_total == 1500
    cfg = _cfg("claude")
    expected = (100 * 2.0 + 100 * 2.5 + 300 * 4.0 + 1000 * 0.2 + 50 * 10.0) / 1e6
    assert reply_cost_usd(reply, cfg) == pytest.approx(expected)


def test_cache_prices_default_to_provider_multiples() -> None:
    cfg = LLMConfig(
        provider="anthropic",
        model="m",
        temperature=None,
        max_tokens=10,
        price_in_per_m=2.0,
        price_out_per_m=10.0,
    )
    assert (cfg.cache_write_price, cfg.cache_write_1h_price, cfg.cache_read_price) == pytest.approx(
        (2.5, 4.0, 0.2)
    )
    assert not cfg.explicit_cache and cfg.max_input_price == cfg.messages_write_price == 2.0
    cached = _cfg("claude")
    assert cached.explicit_cache
    assert (cached.max_input_price, cached.messages_write_price) == (2.5, 2.5)  # both TTLs 5m
    hour = cached.model_copy(update={"options": {"cache": {"prefix_ttl": "1h", "messages_ttl": "5m"}}})
    assert (hour.max_input_price, hour.messages_write_price) == (4.0, 2.5)
    assert not _cfg("gemini").explicit_cache  # implicit caching: no write premium
    # paid tier (ADR-003): actual = list price, no separate nominal prices
    assert cost_usd(1000, 0, _cfg("gemini"), cache_read=1000) == pytest.approx((750 + 75) / 1e6)
    assert _cfg("gemini").nominal() is _cfg("gemini") or not _cfg("gemini").has_nominal_prices


def test_cache_option_validation_and_off_switch() -> None:
    base = _cfg("claude")
    for bad in ({"prefix_ttl": "2h"}, {"prefix_ttl": "5m", "messages_ttl": "1h"}, {"ttl": "5m"}):
        with pytest.raises(ValueError):
            AnthropicAdapter(
                base.model_copy(update={"options": {"cache": bad}}), {}, client=_AnthropicClient()
            )
    off = base.model_copy(update={"options": {"effort": "low"}})
    adapter = AnthropicAdapter(
        off, {}, client=_AnthropicClient(_a_raw([{"type": "text", "text": "ok"}], "end_turn"))
    )
    params = adapter.build_request("sys", CONVERSATION, [TOOL], None)
    assert params["system"] == "sys" and "cache_control" not in params["tools"][-1]
    assert "cache_control" not in params["messages"][-1]["content"][-1]
    reply = adapter.complete("sys", [Message(role="user", content="x")], [], None)
    assert reply.raw is not None and "_cache_breakpoints" not in reply.raw["_request"]
    # prefix only: no message breakpoint; a trailing thinking block is never marked
    prefix_only = AnthropicAdapter(
        base.model_copy(update={"options": {"cache": {"prefix_ttl": "1h", "messages_ttl": None}}}),
        {},
        client=_AnthropicClient(),
    )
    assert (
        "cache_control"
        not in prefix_only.build_request("s", CONVERSATION, [], None)["messages"][-1]["content"][-1]
    )
    msgs = [{"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "s"}]}]
    assert not mark_last_block(msgs, {"type": "ephemeral", "ttl": "5m"})


def test_haiku_matrix_configuration_mirrors_claude_options() -> None:
    haiku = _cfg("claude-haiku")
    assert haiku.model == "claude-haiku-5-5"
    params = AnthropicAdapter(haiku, {}, client=_AnthropicClient()).build_request(
        "sys", CONVERSATION, [TOOL], DECISION_SCHEMA
    )
    assert params["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert "temperature" not in params  # non-default sampling values are a 400 on Haiku 5.5
    assert params["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": DECISION_SCHEMA},
    }
    assert params["tool_choice"] == {"type": "none"}
    llms = yaml.safe_load((APP_DIR / "configs" / "experiment.yaml").read_text())["llms"]
    assert llms == ["claude-haiku", "gemini", "ollama"]  # Sonnet (`claude`) left the matrix 2026-10-08


def test_gemini_key_is_redacted_and_error_not_chained() -> None:
    key = "AIza-secret-test-key"
    leak = genai_errors.ClientError(
        400, {"error": {"code": 400, "message": f"bad key {key}", "status": "INVALID_ARGUMENT"}}
    )
    adapter = GeminiAdapter(_cfg("gemini"), {"GOOGLE_API_KEY": key}, client=_GeminiClient(leak))
    with pytest.raises(LLMError) as info:
        adapter.complete("sys", [Message(role="user", content="x")], [], None)
    assert key not in str(info.value)
    assert "***" in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__context__ is None  # the SDK exception (request, headers) is not attached


@pytest.mark.parametrize(
    "error",
    [
        _a_status_error(anthropic.AuthenticationError, 401),
        _a_status_error(anthropic.PermissionDeniedError, 403),
    ],
)
def test_anthropic_no_retry_on_auth_errors(error: anthropic.APIStatusError) -> None:
    adapter, client = _anthropic(error)
    with pytest.raises(LLMError, match="non-retryable") as info:
        adapter.complete("sys", [Message(role="user", content="x")], [], None)
    assert len(client.create.calls) == 1
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


@pytest.mark.parametrize("code", [401, 403])
def test_gemini_no_retry_on_auth_errors(code: int) -> None:
    error = genai_errors.ClientError(code, {"error": {"code": code, "message": "denied", "status": "DENIED"}})
    adapter, client = _gemini(error)
    with pytest.raises(LLMError, match=f"non-retryable error: ClientError \\(HTTP {code}"):
        adapter.complete("sys", [Message(role="user", content="x")], [], None)
    assert len(client.generate_content.calls) == 1


def test_final_turn_with_empty_tool_list() -> None:
    adapter, client = _anthropic(_a_msg("anthropic_structured.json"))
    reply = adapter.complete("sys", [Message(role="user", content="x")], [], DECISION_SCHEMA)
    sent = client.create.calls[0]
    assert "tools" not in sent
    assert "tool_choice" not in sent
    assert sent["output_config"]["format"]["schema"] == DECISION_SCHEMA
    assert reply.structured is not None

    g_adapter, g_client = _gemini(_g_resp("gemini_structured.json"))
    g_reply = g_adapter.complete("sys", [Message(role="user", content="x")], [], DECISION_SCHEMA)
    config = g_client.generate_content.calls[0]["config"]
    assert config.tools is None
    assert config.tool_config is None
    assert config.response_json_schema == DECISION_SCHEMA
    assert g_reply.structured is not None


def test_retry_records_attempts_and_last_attempt_latency() -> None:
    adapter, _ = _anthropic(
        _a_status_error(anthropic.InternalServerError, 500), _a_msg("anthropic_tool_use.json")
    )
    reply = adapter.complete("sys", [Message(role="user", content="x")], [], None)
    assert reply.raw is not None
    assert reply.raw["_attempts"] == 2


def test_gemini_transport_errors_are_retried() -> None:
    adapter, client = _gemini(
        httpx.RemoteProtocolError("reset"),
        httpx2.ConnectError("refused"),
        _g_resp("gemini_function_call.json"),
    )
    reply = adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert reply.raw is not None
    assert reply.raw["_attempts"] == 3
    assert len(client.generate_content.calls) == 3


def test_replay_requires_same_provider_and_model() -> None:
    blocks = [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "tool_use", "id": "t1", "name": "get_pod_status", "input": {}},
    ]
    turn = {
        "role": "assistant",
        "tool_uses": [ToolUse(id="t1", name="get_pod_status")],
        "provider_state": {"provider": "anthropic", "model": "claude-sonnet-5-5", "content": blocks},
    }
    same = Message.model_validate(turn)
    other = Message.model_validate(
        turn | {"provider_state": {"provider": "anthropic", "model": "claude-sonnet-5", "content": blocks}}
    )
    adapter, _ = _anthropic()
    user = Message(role="user", content="x")
    assert adapter.build_request("s", [user, same], [], None)["messages"][1]["content"] == blocks
    rebuilt = adapter.build_request("s", [user, other], [], None)["messages"][1]["content"]
    assert rebuilt == [{"type": "tool_use", "id": "t1", "name": "get_pod_status", "input": {}}]

    g_state = {"provider": "google", "model": "gemini-2.5-flash", "content": {"role": "model", "parts": []}}
    g_turn = Message(role="assistant", content="hi", provider_state=g_state)
    parts = gemini_map_messages([user, g_turn], "gemini-3.8-flash")[1].parts or []
    assert parts[0].text == "hi"  # rebuilt, not the foreign model's content


def test_shared_decision_schema_is_unchanged_by_provider_sanitizers() -> None:
    assert anthropic.transform_schema(DECISION_SCHEMA) == DECISION_SCHEMA
    assert sanitize_schema(DECISION_SCHEMA) == DECISION_SCHEMA


def test_gemini_implicit_cache_reads_are_split_from_uncached_input() -> None:
    usage = {"promptTokenCount": 300, "cachedContentTokenCount": 200, "candidatesTokenCount": 7}
    adapter, _ = _gemini(_g_raw([{"text": "ok"}], "STOP", usageMetadata=usage))
    reply = adapter.complete("sys", [Message(role="user", content="x")], [], None)
    assert (reply.tokens_in, reply.tokens_cache_read, reply.tokens_cache_write) == (100, 200, 0)
    assert reply.tokens_in_total == 300
    paid = (100 * 0.75 + 200 * 0.075 + 7 * 3.75) / 1e6
    assert reply_cost_usd(reply, _cfg("gemini")) == pytest.approx(paid)  # paid tier (ADR-003)


# ---------------------------------------------------------------------- gemini rate limits (free-tier era)


def _quota_429(quota_id: str | None, delay: str | None = None, value: str = "5") -> genai_errors.ClientError:
    details: list[dict[str, Any]] = [{"@type": "type.googleapis.com/google.rpc.Help", "links": []}]
    if quota_id is not None:
        details.append(
            {
                "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                "violations": [
                    {
                        "quotaMetric": QUOTA_METRIC,
                        "quotaId": quota_id,
                        "quotaDimensions": {"location": "global", "model": "gemini-3.7-flash"},
                        "quotaValue": value,
                    }
                ],
            }
        )
    if delay is not None:
        details.append({"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay})
    body = {
        "error": {
            "code": 429,
            "message": "quota exceeded",
            "status": "RESOURCE_EXHAUSTED",
            "details": details,
        }
    }
    return genai_errors.ClientError(429, body)


QUOTA_METRIC = "generativelanguage.googleapis.com/generate_content_free_tier_requests"
PER_MINUTE = "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
PER_DAY = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"


def test_min_interval_limiter_spaces_requests_across_threads() -> None:
    now = [100.0]
    slept: list[float] = []
    limiter = MinIntervalLimiter(15.0, clock=lambda: now[0], sleep=slept.append)
    assert [limiter.wait(), limiter.wait(), limiter.wait()] == [0.0, 15.0, 30.0]
    now[0] = 200.0  # long after the reserved slots: no wait
    assert limiter.wait() == 0.0
    assert slept == [15.0, 30.0]

    shared = MinIntervalLimiter(1.0, clock=lambda: 0.0, sleep=lambda s: None)
    waits: list[float] = []
    lock = threading.Lock()

    def worker() -> None:
        w = shared.wait()
        with lock:
            waits.append(w)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(waits) == [float(i) for i in range(8)]  # one distinct slot per request


def test_limiter_is_process_wide_per_model_from_options_rpm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # the real `limiter_for`
    monkeypatch.setattr(gemini_adapter, "_LIMITERS", {})
    a = limiter_for("gemini-3.7-flash", 4)
    assert a is not None and a.interval_s == 15.0
    assert limiter_for("gemini-3.7-flash", 4) is a  # shared by every adapter of the model
    assert limiter_for("other-model", 4) is not a
    b = limiter_for("gemini-3.7-flash", 6)
    assert b is not None and b is not a and b.interval_s == 10.0
    assert limiter_for("gemini-3.7-flash", None) is None
    adapter = GeminiAdapter(_cfg("gemini"), {}, client=_GeminiClient())
    assert adapter.limiter is limiter_for("gemini-3.7-flash", 60)  # llms.yaml options.rpm
    assert adapter.limiter is not None and adapter.limiter.interval_s == 1.0
    # options.rpm is client-side only: never part of the request
    assert "rpm" not in json.dumps(adapter.build_config("s", [TOOL], None).model_dump(mode="json"))


def test_quota_error_parsing() -> None:
    q = quota_error(_quota_429(PER_MINUTE, "47s"))
    assert q is not None and q.retry_delay_s == 47.0 and not q.daily
    assert q.violations == ((PER_MINUTE, "5"),)
    d = quota_error(_quota_429(PER_DAY, "3600.5s", value="20"))
    assert d is not None and d.daily and d.retry_delay_s == 3600.5
    assert f"{PER_DAY}=20" in d.describe()
    bare = quota_error(_quota_429(None))
    assert bare is not None and bare.retry_delay_s is None and not bare.daily
    unavailable = genai_errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE"}})
    assert quota_error(unavailable) is None
    assert quota_error(httpx.ReadTimeout("slow")) is None


def test_gemini_per_minute_429_waits_retry_delay_apart_from_transient_retries() -> None:
    adapter, client = _gemini(_quota_429(PER_MINUTE, "2s"), _g_resp("gemini_function_call.json"))
    slept: list[float] = []
    adapter.sleep = slept.append
    reply = adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert reply.stop_reason == "tool_use"
    assert slept == [3.0]  # retryDelay + 1 s margin
    assert reply.raw is not None
    assert reply.raw["_attempts"] == 1  # a 429 is not a transient attempt
    assert reply.raw["_quota_waits_s"] == [3.0]
    assert len(client.generate_content.calls) == 2

    # a 429 without RetryInfo waits the default; transient errors keep their own 3 attempts
    unavailable = genai_errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE"}})
    adapter, client = _gemini(
        unavailable, _quota_429(PER_MINUTE), unavailable, _g_resp("gemini_function_call.json")
    )
    slept = []
    adapter.sleep = slept.append
    reply = adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert slept == [0.0, gemini_adapter.DEFAULT_QUOTA_DELAY_S + 1.0, 0.0]  # backoff, 429, backoff
    assert reply.raw is not None and reply.raw["_attempts"] == 3
    assert len(client.generate_content.calls) == 4


def test_gemini_per_minute_429_wait_is_bounded() -> None:
    adapter, client = _gemini(*[_quota_429(PER_MINUTE, "50s") for _ in range(5)])
    slept: list[float] = []
    adapter.sleep = slept.append
    with pytest.raises(LLMError, match=r"rate limited \(HTTP 429.*PerMinute.*bound 120 s") as info:
        adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert not isinstance(info.value, LLMUnavailable)
    assert slept == [51.0, 51.0]  # a third wait would pass 120 s
    assert len(client.generate_content.calls) == 3
    assert info.value.__context__ is None


def test_gemini_daily_quota_is_unavailable_at_once() -> None:
    adapter, client = _gemini(_quota_429(PER_DAY, "3600s", value="20"), _g_resp("gemini_function_call.json"))
    slept: list[float] = []
    adapter.sleep = slept.append
    with pytest.raises(LLMUnavailable, match="gemini daily quota") as info:
        adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert f"{PER_DAY}=20" in str(info.value)
    assert slept == [] and len(client.generate_content.calls) == 1
    assert info.value.__cause__ is None and info.value.__context__ is None


def test_gemini_rpm_limiter_spaces_every_request() -> None:
    adapter, client = _gemini(
        genai_errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE"}}),
        _g_resp("gemini_function_call.json"),
    )
    spaced: list[float] = []
    adapter.limiter = MinIntervalLimiter(15.0, clock=lambda: 0.0, sleep=spaced.append)
    reply = adapter.complete("sys", [Message(role="user", content="x")], [TOOL], None)
    assert spaced == [15.0]  # the retry waited for the next slot
    assert reply.raw is not None and reply.raw["_rate_wait_s"] == 15.0
    assert len(client.generate_content.calls) == 2
