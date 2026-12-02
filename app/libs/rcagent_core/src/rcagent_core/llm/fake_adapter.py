"""Deterministic scripted LLM: the test oracle for the agent loop and orchestration tests."""

from __future__ import annotations

from typing import Any

from rcagent_core.llm.base import (
    LLMConfig,
    LLMError,
    LLMReply,
    Message,
    StructuredOutputError,
    ToolSpec,
    ToolUse,
)
from rcagent_core.schemas import ActionParams, Decision


class FakeAdapter:
    """Returns the scripted replies in order, one per `complete` call, and records every call.

    `make_adapter("fake")` yields an adapter with an empty script; assign `adapter.script`
    (e.g. `default_script(...)`) before use. It mimics forced output strictly: when `output_schema`
    is given and the next scripted reply has no `structured`, it consumes that reply and raises
    `StructuredOutputError` carrying it (usage included), like the real adapters.
    """

    def __init__(self, config: LLMConfig, script: list[LLMReply] | None = None) -> None:
        self.config = config
        self.script: list[LLMReply] = list(script) if script else []
        self.calls: list[dict[str, Any]] = []
        self._next = 0

    def complete(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        output_schema: dict[str, Any] | None,
    ) -> LLMReply:
        self.calls.append(
            {
                "system": system,
                "messages": list(messages),
                "tools": list(tools),
                "output_schema": output_schema,
            }
        )
        if self._next >= len(self.script):
            raise LLMError("fake script exhausted")
        reply = self.script[self._next]
        self._next += 1  # the call is spent either way, as with a real provider
        if output_schema is not None and reply.structured is None:
            raise StructuredOutputError(reply)
        return reply


def default_script(
    target: str, action: str = "scale_up", fault_hypothesis: str = "cpu_saturation"
) -> list[LLMReply]:
    """Three replies: pod status, service metrics, then the structured Decision for `target`.

    The decision cites both tool calls (`#1`, `#2`: tool-call seqs), so it satisfies P5 with two
    distinct evidence families (pods, metrics). Token counts are fixed: 100 in / 20 out per reply.
    """

    def reply(text: str, tool: ToolUse | None, structured: dict[str, Any] | None, stop: str) -> LLMReply:
        return LLMReply(
            text=text,
            tool_calls=[tool] if tool else [],
            structured=structured,
            tokens_in=100,
            tokens_out=20,
            latency_ms=0,
            stop_reason=stop,
        )

    decision = Decision(
        target=target,
        fault_hypothesis=fault_hypothesis,
        action=action,  # type: ignore[arg-type]  # validated by pydantic
        params=ActionParams(delta=1) if action == "scale_up" else ActionParams(),
        evidence=[
            f"#1 pods of {target} are running but restarted or not ready",
            f"#2 metrics of {target} deviate from the baseline",
        ],
        confidence=0.9,
        abstain=False,
    )
    return [
        reply(
            f"Checking pods of {target}.",
            ToolUse(id="fake-1", name="get_pod_status", args={"service": target}),
            None,
            "tool_use",
        ),
        reply(
            f"Checking metrics of {target}.",
            ToolUse(id="fake-2", name="get_service_metrics", args={"service": target}),
            None,
            "tool_use",
        ),
        # every key present, unset params as null: the shape `decision_output_schema()` mandates
        reply("", None, decision.model_dump(mode="json"), "end_turn"),
    ]
