"""LLM adapter layer: one provider-neutral interface, a deterministic fake and a spend budget."""

from __future__ import annotations

from rcagent_core.llm.base import (
    Caps,
    LLMAdapter,
    LLMConfig,
    LLMError,
    LLMReply,
    LLMsFile,
    LLMUnavailable,
    Message,
    StructuredOutputError,
    ToolSpec,
    ToolUse,
    cost_usd,
    default_llms_path,
    load_llms,
    make_adapter,
    reply_cost_usd,
)
from rcagent_core.llm.budget import Budget, BudgetVerdict
from rcagent_core.llm.fake_adapter import FakeAdapter, default_script

__all__ = [
    "Budget",
    "BudgetVerdict",
    "Caps",
    "FakeAdapter",
    "LLMAdapter",
    "LLMConfig",
    "LLMError",
    "LLMReply",
    "LLMUnavailable",
    "LLMsFile",
    "Message",
    "StructuredOutputError",
    "ToolSpec",
    "ToolUse",
    "cost_usd",
    "default_llms_path",
    "default_script",
    "load_llms",
    "make_adapter",
    "reply_cost_usd",
]
