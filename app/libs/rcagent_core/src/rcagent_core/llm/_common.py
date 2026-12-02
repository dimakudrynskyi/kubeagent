"""Helpers shared by the real provider adapters (retries, timing, JSON, assistant-turn keys).

All three adapters follow one transport policy so that the only varying factor between LLM
configurations is the model (docs/ARCHITECTURE.md, agent section):

- per-call timeout `TIMEOUT_S` = 120 s;
- two retry schedules by error class (the SDKs' own retries are disabled, so the attempt count is
  exact and identical across providers):
  - **overload** (the provider says it has no capacity right now: HTTP 503 / 529, Anthropic
    `overloaded_error`, Gemini `UNAVAILABLE`; each adapter's `is_overload`): up to
    `OVERLOAD_RETRY_ATTEMPTS` = 6 attempts with exponential backoff 2, 4, 8, 16, 30 s (capped at
    30 s; at most 60 s of backoff per call). Overload is a provider-side capacity state that clears
    in tens of seconds; the measured 503 rate of gemini-3.7-flash on 2026-10-07 (2/6 probes) would
    end about a quarter of 8-call incidents in `llm_error` under 3 attempts (ADR-022). The policy is
    shared by all providers so that it does not differ between the compared configurations;
  - **other transient errors** (rate limit 429 / 408, other 5xx, timeouts, connection errors):
    `RETRY_ATTEMPTS` = 3 attempts with backoff 1 s, 2 s (unchanged);
  the schedule is chosen by the error of the failed attempt and indexed by the attempt number, so a
  call makes at most 6 attempts, and a non-overload error after the third attempt is final;
- the reply's `raw` records `_attempts` (attempts made), `_backoff_s` (seconds slept between them)
  and `_retried` (the redacted error of each failed attempt); `latency_ms` is the last attempt's;
- after the last attempt, or on a non-retryable error, `LLMError` naming the provider error type,
  HTTP status and attempt count; secrets are redacted from the message.
- an `LLMError` / `LLMUnavailable` raised by the call itself (an adapter's own verdict, e.g. the
  Gemini quota handling: a per-minute 429 waited out past its bound, a daily quota) passes through
  unchanged and is not retried.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from rcagent_core.llm.base import LLMError, LLMReply, LLMUnavailable, StructuredOutputError

TIMEOUT_S = 120.0
RETRY_ATTEMPTS = 3
RETRY_DELAYS_S: tuple[float, ...] = (1.0, 2.0)  # sleeps before attempts 2 and 3
OVERLOAD_RETRY_ATTEMPTS = 6
OVERLOAD_RETRY_DELAYS_S: tuple[float, ...] = (2.0, 4.0, 8.0, 16.0, 30.0)  # before attempts 2..6
OVERLOAD_STATUS = frozenset({503, 529})  # HTTP statuses of the overload class (all providers)
_MAX_RETRIED_TEXT = 160
_MAX_ERROR_TEXT = 300


@dataclass(frozen=True)
class Attempted[T]:
    """The result of `call_with_retries`: attempt count, last attempt's latency, backoff slept and
    the (redacted) errors of the failed attempts."""

    value: T
    attempts: int
    latency_ms: int
    backoff_s: float = 0.0
    retried: tuple[str, ...] = ()


def _never(exc: Exception) -> bool:
    return False


def call_with_retries[T](
    call: Callable[[], T],
    *,
    provider: str,
    is_retryable: Callable[[Exception], bool],
    describe: Callable[[Exception], str],
    is_overload: Callable[[Exception], bool] = _never,
    secrets: Iterable[str] = (),
    delays: Sequence[float] = RETRY_DELAYS_S,
    overload_delays: Sequence[float] = OVERLOAD_RETRY_DELAYS_S,
    sleep: Callable[[float], None] = time.sleep,
) -> Attempted[T]:
    """Run `call`, retrying transient errors with backoff (module docstring).

    An error for which `is_overload(exc)` holds is retried on `overload_delays` (up to
    `len(overload_delays) + 1` attempts); any other error for which `is_retryable(exc)` holds, on
    `delays` (up to `len(delays) + 1` attempts); the schedule is indexed by the attempt number.
    `describe(exc)` renders the provider error (type, status) for the `LLMError` message; any of
    `secrets` found in it is replaced by `***`. The `LLMError` is raised outside the `except`
    block, so the SDK exception (with its request and headers) is neither chained nor attached as
    context.
    """
    failure = ""
    backoff = 0.0
    retried: list[str] = []
    attempt = 0
    while True:
        attempt += 1
        start = time.perf_counter()
        try:
            value = call()
        except (LLMError, LLMUnavailable):
            raise  # the adapter's own verdict (module docstring)
        except Exception as exc:
            overload = is_overload(exc)
            retryable = overload or is_retryable(exc)
            schedule = overload_delays if overload else delays
            what = redact(describe(exc), secrets)
            if not retryable:
                failure = f"{provider}: non-retryable error: {what}"
                break
            if attempt > len(schedule):
                failure = f"{provider}: failed after {attempt} attempts: {what}"
                break
            delay = schedule[attempt - 1]
            retried.append(what[:_MAX_RETRIED_TEXT])
            sleep(delay)
            backoff += delay
        else:
            return Attempted(
                value=value,
                attempts=attempt,
                latency_ms=elapsed_ms(start),
                backoff_s=round(backoff, 3),
                retried=tuple(retried),
            )
    raise LLMError(failure)


def finalize(
    reply: LLMReply,
    attempted: Attempted[Any],
    *,
    request: dict[str, Any],
    structured_required: bool,
    extra: dict[str, Any] | None = None,
) -> LLMReply:
    """Attach the request settings, attempts, backoff and last-attempt latency; enforce structure.

    Raises `StructuredOutputError` carrying the complete reply (usage included) when structured
    output was required and the turn did not yield a JSON object.
    """
    raw = dict(reply.raw or {})
    raw["_request"] = request
    raw["_attempts"] = attempted.attempts
    raw["_backoff_s"] = attempted.backoff_s
    raw["_retried"] = list(attempted.retried)
    raw.update(extra or {})
    reply = reply.model_copy(update={"raw": raw, "latency_ms": attempted.latency_ms})
    if structured_required and reply.structured is None:
        raise StructuredOutputError(reply)
    return reply


def native_state(state: dict[str, Any] | None, provider: str, model: str) -> dict[str, Any] | None:
    """`provider_state` if it was produced by this provider and configured model, else None."""
    if not state or state.get("provider") != provider or state.get("model") != model:
        return None
    return state


def redact(text: str, secrets: Iterable[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text[:_MAX_ERROR_TEXT]


def elapsed_ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


def parse_json_object(text: str) -> dict[str, Any] | None:
    """The JSON object in `text` (optionally fenced in ```json ... ```), else None."""
    body = text.strip()
    if body.startswith("```"):
        body = body.strip("`").strip()
        if body.startswith("json"):
            body = body[len("json") :]
    try:
        value = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def tool_result_value(content: str) -> Any:
    """A tool result as structured data when it is JSON, else the raw text."""
    try:
        return json.loads(content)
    except (json.JSONDecodeError, ValueError):
        return content
