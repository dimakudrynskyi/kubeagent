"""Provider-neutral LLM interface (docs/ARCHITECTURE.md, agent section).

Three providers (Claude, Gemini, Ollama) and a deterministic `fake` implement `LLMAdapter`.
The agent loop talks only to this interface, so the loop, the policy and the orchestration are
identical across LLMs and the only varying factor is the model. Configurations are fixed
(`configs/llms.yaml`: model, temperature or provider default, max_tokens, provider options such as
thinking effort); no routing, no ensembles.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import yaml
from pydantic import BaseModel, ConfigDict, Field

from rcagent_core.settings import Settings

LLMS_FILE = "llms.yaml"


class LLMUnavailable(Exception):  # noqa: N818 - public name fixed by the spec
    """The adapter cannot be used: missing key/host/module or the provider is unreachable."""


class LLMError(Exception):
    """The provider failed (after the adapter's own retries) or returned an unusable answer.

    The message names the provider error type and HTTP status; the SDK exception is not chained
    (its request/headers never reach logs).
    """


class StructuredOutputError(LLMError):
    """A turn that had to return structured output did not; the call itself succeeded.

    `reply` is the full reply of that call (tokens, latency, `raw`, `stop_reason`), so the caller
    can still charge the budget and log the call; `stop_reason` is the normalized stop reason
    (e.g. `max_tokens`, `refusal`, `end_turn` with non-JSON text).
    """

    def __init__(self, reply: LLMReply) -> None:
        super().__init__(f"{_provider_of(reply)}no structured output (stop_reason={reply.stop_reason})")
        self.reply = reply
        self.stop_reason = reply.stop_reason


def _provider_of(reply: LLMReply) -> str:
    state = reply.provider_state or {}
    return f"{state['provider']}: " if state.get("provider") else ""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LLMConfig(_Model):
    """One fixed LLM configuration; recorded in every run."""

    provider: Literal["anthropic", "google", "ollama", "fake"]
    model: str
    temperature: float | None  # None: the provider default, not sent (see llms.yaml)
    max_tokens: int
    price_in_per_m: float  # USD per 1M uncached input tokens
    price_out_per_m: float  # USD per 1M output tokens
    # Prompt-cache prices, USD per 1M tokens; None = the provider's usual multiple of
    # `price_in_per_m` (writes with the 5-minute TTL 1.25x, with the 1-hour TTL 2x; reads 0.1x).
    price_cache_write_per_m: float | None = None
    price_cache_write_1h_per_m: float | None = None
    price_cache_read_per_m: float | None = None
    # Paid-equivalent ("nominal") prices, USD per 1M tokens, for a configuration billed at other
    # prices than the provider's list price - a free tier (gemini on the morning of 2026-10-07:
    # actual prices 0, ADR-003; records of that time carry them in config_snapshot). Reporting
    # only (`runner export` nominal-cost column); never charged to the budget. None: the actual
    # price. Cache writes have no nominal price (Gemini caches implicitly, without a write
    # charge); the nominal cache-read price defaults to 0.1x the nominal input.
    nominal_price_in_per_m: float | None = None
    nominal_price_out_per_m: float | None = None
    nominal_price_cache_read_per_m: float | None = None
    host_env: str | None = None  # name of the env var holding the host URL (ollama)
    # Provider-specific request settings, sent as configured and recorded with every reply
    # (anthropic: `effort`, `thinking`, `cache`; google: `thinking_level`).
    options: dict[str, Any] = Field(default_factory=dict)

    @property
    def cache_write_price(self) -> float:
        """USD per 1M tokens written to the cache with the 5-minute TTL."""
        return (
            self.price_cache_write_per_m
            if self.price_cache_write_per_m is not None
            else 1.25 * self.price_in_per_m
        )

    @property
    def cache_write_1h_price(self) -> float:
        """USD per 1M tokens written to the cache with the 1-hour TTL."""
        if self.price_cache_write_1h_per_m is not None:
            return self.price_cache_write_1h_per_m
        return 2.0 * self.price_in_per_m

    @property
    def cache_read_price(self) -> float:
        """USD per 1M tokens read from the cache."""
        return (
            self.price_cache_read_per_m
            if self.price_cache_read_per_m is not None
            else 0.1 * self.price_in_per_m
        )

    @property
    def has_nominal_prices(self) -> bool:
        """Nominal (paid-equivalent) prices differ from the actual ones (see the fields)."""
        return self.nominal_price_in_per_m is not None or self.nominal_price_out_per_m is not None

    def nominal(self) -> LLMConfig:
        """This configuration at its nominal prices (itself when it has none); for reporting."""
        if not self.has_nominal_prices:
            return self
        price_in = (
            self.nominal_price_in_per_m if self.nominal_price_in_per_m is not None else self.price_in_per_m
        )
        return self.model_copy(
            update={
                "price_in_per_m": price_in,
                "price_out_per_m": (
                    self.nominal_price_out_per_m
                    if self.nominal_price_out_per_m is not None
                    else self.price_out_per_m
                ),
                "price_cache_read_per_m": (
                    self.nominal_price_cache_read_per_m
                    if self.nominal_price_cache_read_per_m is not None
                    else 0.1 * price_in
                ),
            }
        )

    @property
    def explicit_cache(self) -> bool:
        """The adapter places cache breakpoints itself (anthropic `options.cache`), so input tokens
        may be billed at a cache-write price."""
        return self.provider == "anthropic" and bool(self.options.get("cache"))

    def _write_price(self, ttl: str | None) -> float:
        """Upper bound of the price per 1M input tokens under a breakpoint with `ttl` (None: no
        breakpoint, billed as plain input)."""
        write = {"5m": self.cache_write_price, "1h": self.cache_write_1h_price}.get(
            ttl or "", self.price_in_per_m
        )
        return max(self.price_in_per_m, write)

    @property
    def messages_write_price(self) -> float:
        """Upper bound of the price per 1M conversation tokens not yet in the cache: a cache write
        with the messages TTL of `options.cache` (anthropic), else the input price."""
        if not self.explicit_cache:
            return self.price_in_per_m
        return self._write_price(self.options["cache"].get("messages_ttl"))

    @property
    def max_input_price(self) -> float:
        """Upper bound of the price per 1M tokens of the cold system prompt + tool definitions
        (budget reserve): a cache write with the configured TTLs, else the input price."""
        if not self.explicit_cache:
            return self.price_in_per_m
        cache = self.options["cache"]
        return max(self._write_price(cache.get("prefix_ttl")), self._write_price(cache.get("messages_ttl")))


class Caps(_Model):
    incident_usd: float
    daily_usd: float
    # Spend over all days of the ledger (2026-10-08: the whole remaining API budget is $20, ADR-003);
    # None = no total cap.
    total_usd: float | None = None


class LLMsFile(_Model):
    """`configs/llms.yaml`."""

    version: int
    prices_date: date
    caps: Caps
    providers: dict[str, LLMConfig]


def default_llms_path(configs_dir: Path | None = None) -> Path:
    """`<configs_dir>/llms.yaml`; `configs_dir` defaults to `Settings.configs_dir` (CONFIGS_DIR)."""
    return (configs_dir if configs_dir is not None else Settings().configs_dir) / LLMS_FILE


def load_llms(path: Path | None = None) -> LLMsFile:
    return LLMsFile.model_validate(yaml.safe_load((path or default_llms_path()).read_text()))


class ToolSpec(_Model):
    """A read-only tool offered to the model."""

    name: str
    description: str
    input_schema: dict[str, Any]  # JSON Schema of the arguments


class ToolUse(_Model):
    """A tool call requested by the model."""

    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class Message(_Model):
    """Provider-neutral conversation item. Adapters map it as follows:

    - role "user": plain user text (`content`).
    - role "assistant": the model's earlier turn, `content` (may be empty) plus `tool_uses`
      (Anthropic: text + `tool_use` blocks; Gemini: text + `functionCall` parts; Ollama:
      `content` + `tool_calls`).
    - role "tool": the result of the tool use `tool_use_id`; `content` is always the text of a
      JSON object (the result, or the error object when `is_error`). Anthropic: a `tool_result`
      block inside a user message (consecutive tool messages merge into one user message);
      Gemini: a `functionResponse` part matched by the tool name of that `tool_use_id`; Ollama:
      role "tool" message.

    `provider_state` (assistant role only) is the opaque, JSON-serialisable native form of the
    turn that the adapter returned in `LLMReply.provider_state` (Anthropic: content blocks with
    signed thinking blocks; Gemini: parts with thought signatures). The agent loop copies it into
    the assistant message and the transcript records it; adapters replay it verbatim when it
    comes from their provider (required for multi-turn tool use with thinking) and fall back to
    `content` / `tool_uses` otherwise. Resuming from a stored transcript therefore keeps it.
    """

    role: Literal["user", "assistant", "tool"]
    content: str = ""
    tool_uses: list[ToolUse] = Field(default_factory=list)
    tool_use_id: str | None = None
    is_error: bool = False
    provider_state: dict[str, Any] | None = None


class LLMReply(_Model):
    """One model turn.

    Input tokens are split by how they are billed: `tokens_in` = uncached input (full input
    price), `tokens_cache_write` = written to the prompt cache (of which `tokens_cache_write_1h`
    with the 1-hour TTL), `tokens_cache_read` = served from the cache; their sum
    (`tokens_in_total`) is the size of the prompt. `tokens_out` includes thinking / thought
    tokens, which providers bill as output. `stop_reason` is normalized: `tool_use`, `end_turn`,
    `max_tokens`, `refusal`, or the provider's own value. `raw` is the JSON-serialisable provider
    response plus `_request`, the request settings exactly as sent (without system, tools and
    messages). `provider_state` must be copied into the assistant `Message` of this turn.
    """

    text: str
    tool_calls: list[ToolUse] = Field(default_factory=list)
    structured: dict[str, Any] | None = None  # parsed final Decision JSON (forced-output mode)
    tokens_in: int  # uncached input tokens
    tokens_out: int
    latency_ms: int
    stop_reason: str
    raw: dict[str, Any] | None = None  # provider response for the audit trail
    provider_state: dict[str, Any] | None = None  # native turn for replay (see `Message`)
    tokens_cache_write: int = 0  # all TTLs
    tokens_cache_write_1h: int = 0  # the part of `tokens_cache_write` with the 1-hour TTL
    tokens_cache_read: int = 0

    @property
    def tokens_in_total(self) -> int:
        """All input tokens of the call (uncached + cache writes + cache reads)."""
        return self.tokens_in + self.tokens_cache_write + self.tokens_cache_read


@runtime_checkable
class LLMAdapter(Protocol):
    """Single-turn completion over a provider-neutral conversation.

    `complete(system, messages, tools, output_schema)`:

    - `output_schema is None`: the model may call tools (`tool_calls`) or answer in `text`.
    - `output_schema` given: the adapter must force a structured final answer conforming to the
      schema and return it parsed in `structured`. Tools may still be listed (providers require
      the definitions to render earlier tool messages) but must not be called.

    Adapters retry transient errors themselves; they raise `LLMUnavailable` when the provider
    cannot be used at all and `LLMError` when it fails after the retries or returns an answer that
    cannot be used (e.g. forced output that is not JSON).
    """

    config: LLMConfig

    def complete(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        output_schema: dict[str, Any] | None,
    ) -> LLMReply: ...


def cost_usd(
    tokens_in: int,
    tokens_out: int,
    cfg: LLMConfig,
    *,
    cache_read: int = 0,
    cache_write: int = 0,
    cache_write_1h: int = 0,
) -> float:
    """Cost of one call in USD from the configured per-million-token prices.

    `tokens_in` = uncached input; `cache_write` = all tokens written to the cache, of which
    `cache_write_1h` with the 1-hour TTL (the rest with the 5-minute TTL); `cache_read` = tokens
    served from the cache.
    """
    write_5m = max(0, cache_write - cache_write_1h)
    return (
        tokens_in * cfg.price_in_per_m
        + write_5m * cfg.cache_write_price
        + cache_write_1h * cfg.cache_write_1h_price
        + cache_read * cfg.cache_read_price
        + tokens_out * cfg.price_out_per_m
    ) / 1_000_000


def reply_cost_usd(reply: LLMReply, cfg: LLMConfig) -> float:
    """`cost_usd` of one reply, with its cache usage."""
    return cost_usd(
        reply.tokens_in,
        reply.tokens_out,
        cfg,
        cache_read=reply.tokens_cache_read,
        cache_write=reply.tokens_cache_write,
        cache_write_1h=reply.tokens_cache_write_1h,
    )


def make_adapter(name: str, llms: LLMsFile, env: Mapping[str, str]) -> LLMAdapter:
    """Build the adapter for the configuration `name` of `llms.yaml`.

    `make_adapter("fake")` returns a `FakeAdapter` with an empty script; tests and the
    orchestrator assign `adapter.script = default_script(...)` (or their own replies). Real
    adapters are imported lazily so a missing SDK or module only fails when that provider is used.
    """
    try:
        cfg = llms.providers[name]
    except KeyError:
        raise KeyError(f"unknown LLM configuration {name!r}; known: {sorted(llms.providers)}") from None

    if cfg.provider == "fake":
        return _load_class("fake_adapter", "FakeAdapter")(cfg)  # type: ignore[no-any-return]
    module, cls = _REAL_ADAPTERS[cfg.provider]
    try:
        adapter_cls = _load_class(module, cls)
    except ImportError as exc:
        if exc.name == f"rcagent_core.llm.{module}":  # the adapter module itself
            raise LLMUnavailable(f"{cfg.provider} adapter not implemented yet ({exc})") from exc
        raise LLMUnavailable(f"{cfg.provider} SDK not installed ({exc.name}): {exc}") from exc
    return adapter_cls(cfg, env)  # type: ignore[no-any-return]


_REAL_ADAPTERS = {
    "anthropic": ("anthropic_adapter", "AnthropicAdapter"),
    "google": ("gemini_adapter", "GeminiAdapter"),
    "ollama": ("ollama_adapter", "OllamaAdapter"),
}


def _load_class(module: str, name: str) -> Any:
    """Import `rcagent_core.llm.<module>.<name>` lazily (SDKs are needed only for used providers)."""
    return getattr(importlib.import_module(f"rcagent_core.llm.{module}"), name)
