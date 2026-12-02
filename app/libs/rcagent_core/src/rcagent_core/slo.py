"""SLO checker of the loop: the "before" measurement and the post-action verification
(docs/policy.md "Верифікація результату"; ARCHITECTURE.md §5 step 7; ADR-025).

One measurement covers all services. A service is unhealthy when its p99 > p99_factor x baseline p99
and p99 - baseline p99 > p99_floor_ms (the floor keeps the ~1-5 ms jitter of fast services from
reading as a regression, ADR-025), or its error rate ≥ the error threshold ("Уточнення" item 5). The
measurement passes when the user-facing service (frontend) is healthy.

Sparse services (ADR-027): a non-frontend service with fewer than `min_calls_per_window` calls in the
SLO rate window is not judged — at ~20 calls per 2 m its p99 is the slowest single call and one failed
call is 5 % errors (smoke3 07.10.2026) — and is listed in `SloCheck.insufficient_data`; with enough
calls its error criterion also needs ≥ `min_failed_calls` failed calls (= error ratio x calls). The
frontend is always judged by the passport criterion. A series source without `{service}_calls`
columns (records and fakes before ADR-027) judges every service as before.

Verification (series-based, ADR-025): wait T_wait, then measure every interval, at
T_wait + i x interval for i = 0..verify_window // interval. A check is GOOD when it passes and no
service regressed relative to the measurement right before the action (`schemas.regressed`;
regressed services are collateral, U2). The action succeeds as soon as `checks` consecutive checks
are good (the series); polling stops there. No such series by the end of the window = failure. So a
recovery with a transient tail (p99 still high for a check or two after T_wait) is accepted, while a
regression that persists into the steady state still fails the action. `SloCheck.passed` keeps its
meaning (frontend healthy); the regression condition is a property of the series: a series whose
checks pass but show a regression is not accepted and polling continues. The judged series
(`SloCheck.series=True`) is the successful one, or the last `checks` measurements on failure; the
collateral is judged on it only (steady state, not the transient tail).

Windowing: each measurement queries the last `window_s` seconds (default 45 s, the same as the
runner's health check) of the SLO series and takes the last sample, forward-filled across scrape
gaps. Every sample is already a rate over the SLO rate window (`FeatureMatrixBuilder.slo_window`,
2 m on the stand), which is what smooths p99 at ~5 rps; the 45 s window only bridges a missing
scrape. `SloCheck.t` is the end of the measurement window. T_wait = 120 s equals the 2 m rate
window (ADR-024), so the first verify measurement contains only post-action traffic.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

import pandas as pd

from rcagent_core.catalog import ACTIONABLE
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import Baseline, SloCheck, regressed

SLO_SERVICE = "frontend"


class SloSeriesSource(Protocol):
    """What the checker needs from `FeatureMatrixBuilder`."""

    def build_slo_all(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame: ...


@dataclass
class VerifyResult:
    checks: list[SloCheck]  # every measurement taken, the judged series marked `series=True`
    passed: bool  # `checks` consecutive good checks within the window
    collateral: list[str]  # regressed in the judged series relative to the before-check (U2)
    t_recovered: datetime | None  # `t` of the first check of the successful series
    t_confirmed: datetime | None = None  # `t` of the last check of the successful series
    timed_out: bool = False  # polling stopped at the caller's deadline before a series completed

    @property
    def series(self) -> list[SloCheck]:
        return [c for c in self.checks if c.series]


def _value(row: pd.Series | None, column: str) -> float | None:
    if row is None or column not in row.index:
        return None
    v = float(row[column])
    return None if math.isnan(v) else v


class SloChecker:
    def __init__(
        self,
        builder: SloSeriesSource,
        cfg: PolicyConfig,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        *,
        window_s: int = 45,
        service: str = SLO_SERVICE,
    ) -> None:
        self.builder = builder
        self.cfg = cfg
        self.clock = clock or (lambda: datetime.now(UTC))
        self.sleep = sleep
        self.window_s = window_s
        self.service = service

    def measure(
        self,
        baseline: Baseline,
        seq: int,
        kind: Literal["before", "verify"] = "before",
        action_id: str | None = None,
    ) -> SloCheck:
        """One measurement over the application services (ACTIONABLE) present in `baseline`.

        Missing data: a service with neither p99 nor error samples in the window is listed in
        `no_data` and is NOT unhealthy — except the SLO service itself, which must be observable to
        pass (a crashed frontend emits no spans; "no data" must not read as recovery). The SLO service
        missing from the baseline is likewise unhealthy and listed in `no_data` (no reference). Any
        other service whose baseline p99 is 0 (no latency series in the baseline window) is judged on
        errors only.

        Sparse services (ADR-027): a service other than the SLO service with a known call count
        below `cfg.min_calls_per_window` is listed in `insufficient_data` and not judged; above it
        its error criterion needs error rate ≥ `cfg.error_rate` AND ≥ `cfg.min_failed_calls` failed
        calls. An unknown call count (no `{service}_calls` sample) leaves the service judged as before.
        """
        now = self.clock()
        frame = self.builder.build_slo_all(now - timedelta(seconds=self.window_s), now)
        row = frame.iloc[-1] if len(frame) else None
        p99: dict[str, float] = {}
        err: dict[str, float] = {}
        unhealthy: set[str] = set()
        no_data: list[str] = []
        calls: dict[str, float] = {}
        insufficient: list[str] = []
        if self.service not in baseline.p99_ms:
            # No reference for the SLO service: it can never pass silently.
            unhealthy.add(self.service)
            no_data.append(self.service)
        for svc in (name for name in ACTIONABLE if name in baseline.p99_ms):
            base = baseline.p99_ms[svc]
            p = _value(row, f"{svc}_latency-99")
            e = _value(row, f"{svc}_error")
            if p is not None:
                p99[svc] = p
            if e is not None:
                err[svc] = e
            n = _value(row, f"{svc}_calls")
            if n is not None:
                calls[svc] = n
            if p is None and e is None:
                no_data.append(svc)
                if svc == self.service:
                    unhealthy.add(svc)
                continue
            sparse_n = n if svc != self.service else None  # the frontend is always judged
            if sparse_n is not None and sparse_n < self.cfg.min_calls_per_window:
                insufficient.append(svc)  # too few calls to judge (ADR-027)
                continue
            slow = p is not None and base > 0 and p > self.cfg.p99_bound(base)
            failing = e is not None and e >= self.cfg.error_rate
            if failing and e is not None and sparse_n is not None:
                # failed calls = error ratio x calls; the small tolerance absorbs rate extrapolation
                failing = e * sparse_n >= self.cfg.min_failed_calls - 1e-6
            if slow or failing:
                unhealthy.add(svc)
        return SloCheck(
            seq=seq,
            t=now,
            kind=kind,
            action_id=action_id,
            p99_ms=p99,
            error_rate=err,
            shed_rate_429=_value(row, "shed_rate_429"),  # None = not measured
            unhealthy=sorted(unhealthy),
            no_data=sorted(no_data),
            calls=calls,
            insufficient_data=sorted(insufficient),
            passed=self.service not in unhealthy,
        )

    def verify(
        self,
        baseline: Baseline,
        before: SloCheck,
        seq0: int,
        *,
        action_id: str | None,
        deadline: datetime | None = None,
        t_wait_seconds: float | None = None,
        kind: Literal["before", "verify"] = "verify",
    ) -> VerifyResult:
        """Series-based verification (module docstring): sleep `t_wait_seconds`, then measure every
        `check_interval_seconds` (seqs `seq0`, `seq0 + 1`, …) until `checks` consecutive good checks
        (success, polling stops) or until `max_verify_checks` measurements (window exhausted:
        failure). `action_id` is required (keyword) so the caller links the checks to the action.

        `deadline`: a measurement that would fall after it is not taken; the checker sleeps until
        the deadline and returns `passed=False, timed_out=True` (the caller treats it as a timeout).

        `t_wait_seconds` overrides `cfg.t_wait_seconds` before the first measurement and `kind` the
        kind of the measurements: the re-check after a rollback (ADR-026) passes 0 (the settle wait
        already happened) and "before" (no action is verified; the checks carry no `action_id`).
        """
        cfg = self.cfg
        checks: list[SloCheck] = []
        streak = 0
        timed_out = False
        for i in range(cfg.max_verify_checks):
            first_wait = cfg.t_wait_seconds if t_wait_seconds is None else t_wait_seconds
            wait = first_wait if i == 0 else cfg.check_interval_seconds
            if deadline is not None and self.clock() + timedelta(seconds=wait) > deadline:
                self.sleep(max(0.0, (deadline - self.clock()).total_seconds()))
                timed_out = True
                break
            self.sleep(wait)
            check = self.measure(baseline, seq0 + i, kind=kind, action_id=action_id)
            checks.append(check)
            streak = streak + 1 if check.passed and not regressed(before, check) else 0
            if streak >= cfg.checks:
                break
        passed = streak >= cfg.checks
        n_series = min(cfg.checks, len(checks))
        first = len(checks) - n_series
        checks = [c.model_copy(update={"series": j >= first}) for j, c in enumerate(checks)]
        series = checks[first:]
        return VerifyResult(
            checks=checks,
            passed=passed,
            collateral=sorted({s for c in series for s in regressed(before, c)}),
            t_recovered=series[0].t if passed else None,
            t_confirmed=series[-1].t if passed else None,
            timed_out=timed_out and not passed,
        )
