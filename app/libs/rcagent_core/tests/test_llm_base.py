"""LLM adapter interface, fake adapter, configs and spend budget."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from rcagent_core.llm import (
    Budget,
    Caps,
    FakeAdapter,
    LLMAdapter,
    LLMError,
    LLMUnavailable,
    StructuredOutputError,
    base,
    cost_usd,
    default_script,
    load_llms,
    make_adapter,
)
from rcagent_core.schemas import Decision, decision_output_schema

APP_DIR = Path(__file__).resolve().parents[3]
LLMS_YAML = APP_DIR / "configs" / "llms.yaml"
SCHEMA = {"type": "object"}


def _fake() -> FakeAdapter:
    adapter = make_adapter("fake", load_llms(LLMS_YAML), {})
    assert isinstance(adapter, FakeAdapter)
    return adapter


def test_load_llms_and_cost() -> None:
    llms = load_llms(LLMS_YAML)
    assert llms.caps.incident_usd == 0.25
    assert llms.caps.daily_usd == 10.0
    assert set(llms.providers) == {"claude", "claude-haiku", "gemini", "ollama", "fake"}
    assert llms.providers["claude"].temperature is None  # rejected by claude-sonnet-5-5
    assert llms.providers["claude"].options == {
        "effort": "low",
        "thinking": {"type": "adaptive", "display": "summarized"},
        "cache": {"prefix_ttl": "5m", "messages_ttl": "5m"},
    }
    assert llms.providers["gemini"].temperature is None  # provider default (Gemini 3 guidance)
    gemini = llms.providers["gemini"]
    assert gemini.options == {"thinking_level": "LOW", "rpm": 60}  # rpm: client-side, not sent
    # paid tier restored 2026-10-07 (ADR-003): actual = list prices, nominal = actual
    assert gemini.model == "gemini-3.7-flash"
    assert not gemini.has_nominal_prices and not llms.providers["claude"].has_nominal_prices
    assert gemini.nominal() is gemini
    assert llms.providers["claude"].nominal() is llms.providers["claude"]
    assert cost_usd(10_000, 2_000, gemini, cache_read=10_000) == pytest.approx(
        (10_000 * 0.75 + 2_000 * 3.75 + 10_000 * 0.075) / 1e6
    )
    # a free-tier entry (as recorded in config_snapshot on 2026-10-07): actual 0, nominal = list
    free = gemini.model_copy(
        update={
            "price_in_per_m": 0.0,
            "price_out_per_m": 0.0,
            "price_cache_read_per_m": 0.0,
            "nominal_price_in_per_m": 0.75,
            "nominal_price_out_per_m": 3.75,
            "nominal_price_cache_read_per_m": 0.075,
        }
    )
    assert cost_usd(10_000, 2_000, free) == 0.0 and free.has_nominal_prices
    assert cost_usd(10_000, 2_000, free.nominal()) == cost_usd(10_000, 2_000, gemini)
    assert llms.providers["claude"].max_tokens == llms.providers["gemini"].max_tokens == 8000
    assert llms.providers["ollama"].host_env == "OLLAMA_HOST"
    assert cost_usd(10_000, 2_000, llms.providers["claude"]) == pytest.approx(0.04)
    assert cost_usd(10_000, 2_000, llms.providers["fake"]) == 0.0


def test_default_script_order_and_decision() -> None:
    adapter = _fake()
    adapter.script = default_script("cartservice")
    assert isinstance(adapter, LLMAdapter)
    r1 = adapter.complete("sys", [], [], None)
    r2 = adapter.complete("sys", [], [], None)
    r3 = adapter.complete("sys", [], [], SCHEMA)
    assert [c.name for c in r1.tool_calls] == ["get_pod_status"]
    assert r1.tool_calls[0].args == {"service": "cartservice"}
    assert [c.name for c in r2.tool_calls] == ["get_service_metrics"]
    assert r3.tool_calls == [] and r3.structured is not None
    decision = Decision.model_validate(r3.structured)
    assert list(r3.structured) == decision_output_schema()["required"]  # schema-shaped
    assert r3.structured["params"] == {"delta": 1, "rps": None, "to_revision": None}
    assert decision.target == "cartservice"
    assert decision.action == "scale_up"
    assert decision.fault_hypothesis == "cpu_saturation"
    assert decision.confidence == 0.9 and not decision.abstain
    assert any("#1" in e for e in decision.evidence) and any("#2" in e for e in decision.evidence)
    assert all((r.tokens_in, r.tokens_out, r.latency_ms) == (100, 20, 0) for r in (r1, r2, r3))
    assert len(adapter.calls) == 3
    assert adapter.calls[2]["output_schema"] == SCHEMA


def test_default_script_custom_action() -> None:
    adapter = _fake()
    adapter.script = default_script("frontend", action="restart_pod", fault_hypothesis="oom")
    adapter.complete("s", [], [], None)
    adapter.complete("s", [], [], None)
    decision = Decision.model_validate(adapter.complete("s", [], [], SCHEMA).structured)
    assert (decision.target, decision.action, decision.fault_hypothesis) == (
        "frontend",
        "restart_pod",
        "oom",
    )


def test_script_exhaustion_raises() -> None:
    adapter = _fake()
    with pytest.raises(LLMError, match="fake script exhausted"):
        adapter.complete("s", [], [], None)


def test_forced_output_without_structured_raises() -> None:
    adapter = _fake()
    adapter.script = default_script("cartservice")
    with pytest.raises(StructuredOutputError) as info:
        adapter.complete("s", [], [], SCHEMA)  # next reply is a tool call
    assert isinstance(info.value, LLMError)
    assert info.value.stop_reason == "tool_use"
    assert info.value.reply.tokens_in == 100  # usage survives for the budget


def test_make_adapter_errors() -> None:
    llms = load_llms(LLMS_YAML)
    with pytest.raises(KeyError, match="unknown LLM configuration"):
        make_adapter("gpt", llms, {})
    # Real providers without keys/host: LLMUnavailable (at build time or, for Ollama, on use).
    for name in ("claude", "gemini"):
        with pytest.raises(LLMUnavailable):
            make_adapter(name, llms, {})
    with pytest.raises(LLMUnavailable):
        make_adapter("ollama", llms, {}).complete("s", [], [], None)


def test_make_adapter_missing_module_vs_missing_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    llms = load_llms(LLMS_YAML)
    monkeypatch.setitem(base._REAL_ADAPTERS, "anthropic", ("no_such_adapter", "X"))
    with pytest.raises(LLMUnavailable, match="adapter not implemented yet"):
        make_adapter("claude", llms, {})

    def missing_sdk(module: str, name: str) -> None:
        raise ImportError("No module named 'google'", name="google")

    monkeypatch.setattr(base, "_load_class", missing_sdk)
    with pytest.raises(LLMUnavailable, match=r"SDK not installed \(google\)"):
        make_adapter("gemini", llms, {})


def _clock(box: list[datetime]):  # type: ignore[no-untyped-def]
    return lambda: box[0]


def test_budget_caps_and_persistence(tmp_path: Path) -> None:
    now = [datetime(2026, 10, 20, 12, 0, tzinfo=UTC)]
    caps = Caps(incident_usd=0.25, daily_usd=0.40)
    budget = Budget(tmp_path, caps, _clock(now))
    assert budget.spent_today() == 0.0
    assert budget.allow("i1", 0.25)
    assert not budget.allow("i1", 0.26)  # incident cap
    budget.charge("i1", 0.20)
    assert budget.spent_incident("i1") == pytest.approx(0.20)
    assert budget.allow("i1", 0.05)
    assert not budget.allow("i1", 0.06)
    budget.charge("i2", 0.15)
    assert budget.spent_today() == pytest.approx(0.35)
    assert not budget.allow("i3", 0.06)  # daily cap, incident cap untouched
    assert budget.allow("i3", 0.05)

    again = Budget(tmp_path, caps, _clock(now))  # persistence across instances
    assert again.spent_today() == pytest.approx(0.35)
    assert again.spent_incident("i2") == pytest.approx(0.15)
    assert (tmp_path / "2026-10-20.json").exists()
    assert not list(tmp_path.glob("*.tmp*"))


def test_budget_utc_day_rollover(tmp_path: Path) -> None:
    now = [datetime(2026, 10, 20, 23, 59, tzinfo=UTC)]
    budget = Budget(tmp_path, Caps(incident_usd=0.25, daily_usd=0.30), _clock(now))
    budget.charge("i1", 0.30)
    assert not budget.allow("i2", 0.01)
    now[0] = datetime(2026, 10, 21, 0, 1, tzinfo=UTC)
    assert budget.spent_today() == 0.0
    assert budget.allow("i2", 0.01)
    budget.charge("i2", 0.10)
    assert (tmp_path / "2026-10-20.json").exists()
    assert (tmp_path / "2026-10-21.json").exists()
    now[0] = datetime(2026, 10, 20, 23, 59, tzinfo=UTC)
    assert budget.spent_today() == pytest.approx(0.30)  # old day file untouched
