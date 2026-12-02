"""SLO checker with a scripted series source and a fake clock; build_slo_all on a fake Prometheus."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from rcagent_core.features import FeatureMatrixBuilder
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import Baseline, regressed
from rcagent_core.slo import SloChecker
from rcagent_core.telemetry.prometheus import Series

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
CFG = PolicyConfig.load(Path(__file__).resolve().parents[3] / "configs" / "policy.yaml")
# the protocol of records before ADR-025: exactly M checks that must all pass, no p99 floor
LEGACY = CFG.model_copy(update={"verify_window_seconds": None, "p99_floor_ms": 0.0})
BASE = Baseline(
    t_from=T0 - timedelta(minutes=5),
    t_to=T0,
    p99_ms={
        "frontend": 50.0,
        "cartservice": 20.0,
        "checkoutservice": 100.0,
        "redis-cart": 0.0,
        "loadgenerator": 0.0,  # not an application service: never measured
    },
    error_rate={},
    rps={"frontend": 5.6},
)
HEALTHY = {"frontend": (40.0, 0.0), "cartservice": (15.0, 0.0), "checkoutservice": (90.0, 0.0)}

Sample = dict[str, tuple[float, float]]  # service -> (p99 ms, error ratio)


class FakeClock:
    def __init__(self) -> None:
        self.now = T0
        self.sleeps: list[float] = []

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)


class ScriptedSource:
    """Returns one scripted measurement per call (as the last row of a 2-row frame)."""

    def __init__(self, samples: list[Sample], shed: float = 0.0) -> None:
        self.samples = list(samples)
        self.shed = shed
        self.windows: list[tuple[datetime, datetime]] = []

    def build_slo_all(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        self.windows.append((start, end))
        sample = self.samples.pop(0)
        row: dict[str, float] = {"time": end.timestamp(), "shed_rate_429": self.shed}
        for svc, (p99, err) in sample.items():
            row[f"{svc}_latency-99"] = p99
            row[f"{svc}_error"] = err
        stale = {k: (9999.0 if k != "time" else v - step_s) for k, v in row.items()}
        return pd.DataFrame([stale, row])


def checker(
    samples: list[Sample], shed: float = 0.0, cfg: PolicyConfig = LEGACY
) -> tuple[SloChecker, FakeClock, ScriptedSource]:
    clock = FakeClock()
    src = ScriptedSource(samples, shed)
    return SloChecker(src, cfg, clock=clock, sleep=clock.sleep), clock, src


def test_measure_unhealthy_set_and_window() -> None:
    chk, _, src = checker(
        [{"frontend": (61.0, 0.0), "cartservice": (15.0, 0.01), "checkoutservice": (119.0, 0.0)}], shed=0.3
    )
    m = chk.measure(BASE, seq=1)
    assert src.windows == [(T0 - timedelta(seconds=45), T0)]
    assert m.t == T0 and m.kind == "before" and m.action_id is None  # t = end of the window
    assert m.unhealthy == ["cartservice", "frontend"]  # 61 > 1.2·50; error 1 % ≥ 1 %; 119 ≤ 120
    assert not m.passed
    assert m.shed_rate_429 == 0.3
    assert m.p99_ms["checkoutservice"] == 119.0 and m.error_rate["cartservice"] == 0.01
    assert m.no_data == ["redis-cart"]  # in the baseline, no samples: listed, not unhealthy


def test_shed_rate_not_measured_is_none() -> None:
    chk, _, _ = checker([HEALTHY], shed=math.nan)
    m = chk.measure(BASE, seq=1)
    assert m.shed_rate_429 is None and m.passed


def test_missing_frontend_is_not_a_pass() -> None:
    chk, _, _ = checker([{"cartservice": (15.0, 0.0)}])
    m = chk.measure(BASE, seq=1)
    assert "frontend" in m.no_data and m.unhealthy == ["frontend"] and not m.passed


def test_frontend_missing_from_baseline_is_not_a_pass() -> None:
    chk, _, _ = checker([HEALTHY])
    no_ref = BASE.model_copy(update={"p99_ms": {"cartservice": 20.0}})
    m = chk.measure(no_ref, seq=1)
    assert m.unhealthy == ["frontend"] and "frontend" in m.no_data and not m.passed


def test_verify_requires_explicit_action_id() -> None:
    chk, _, _ = checker([HEALTHY, HEALTHY, HEALTHY])
    before = checker([{"frontend": (300.0, 0.0)}])[0].measure(BASE, 1)
    with pytest.raises(TypeError):
        chk.verify(BASE, before, 2)  # type: ignore[call-arg]
    r = chk.verify(BASE, before, 2, action_id=None)
    assert r.passed and all(c.action_id is None for c in r.checks)


def test_verify_passes_with_schedule() -> None:
    chk, clock, _ = checker([HEALTHY, HEALTHY, HEALTHY])
    before_check = checker([{"frontend": (300.0, 0.2), "cartservice": (90.0, 0.0)}])[0].measure(BASE, 1)
    r = chk.verify(BASE, before_check, seq0=2, action_id="act_1")
    tw, step = CFG.t_wait_seconds, CFG.check_interval_seconds
    assert clock.sleeps == [tw, step, step]
    assert [c.seq for c in r.checks] == [2, 3, 4]
    assert all(c.kind == "verify" and c.action_id == "act_1" for c in r.checks)
    assert [c.t for c in r.checks] == [T0 + timedelta(seconds=s) for s in (tw, tw + step, tw + 2 * step)]
    assert r.passed and r.collateral == [] and not r.timed_out
    assert r.t_recovered == T0 + timedelta(seconds=tw)
    assert r.t_confirmed == T0 + timedelta(seconds=tw + 2 * step)
    assert all(c.series for c in r.checks)


def test_verify_fails_on_frontend() -> None:
    slow = {**HEALTHY, "frontend": (70.0, 0.0)}
    chk, clock, _ = checker([HEALTHY, slow, HEALTHY])
    before = checker([{"frontend": (300.0, 0.0)}])[0].measure(BASE, 1)
    r = chk.verify(BASE, before, seq0=2, action_id=None)
    assert not r.passed and r.t_recovered is None
    assert r.collateral == []  # frontend was already unhealthy before
    step = CFG.check_interval_seconds
    assert len(r.checks) == 3 and clock.sleeps == [CFG.t_wait_seconds, step, step]  # no early exit


def test_verify_collateral() -> None:
    hurt = {**HEALTHY, "cartservice": (25.0, 0.0)}  # 25 > 1.2·20
    chk, _, _ = checker([HEALTHY, hurt, HEALTHY])
    before = checker([{"frontend": (300.0, 0.0), "cartservice": (15.0, 0.0)}])[0].measure(BASE, 1)
    assert before.unhealthy == ["frontend"]
    r = chk.verify(BASE, before, seq0=2, action_id="act_1")
    assert all(c.passed for c in r.checks)  # frontend fine every time …
    assert not r.passed and r.collateral == ["cartservice"]  # … but a healthy service regressed (U2)


# ---------------------------------------------------------------------------- build_slo_all

STEP = 15
ROWS = 4


class FakeProm:
    def __init__(self, shed: bool) -> None:
        self.grid = [int(T0.timestamp()) + i * STEP for i in range(ROWS)]
        self.shed = shed
        self.exprs: list[str] = []

    def _s(self, labels: dict[str, str], values: list[float]) -> Series:
        return Series(labels=labels, values=[(float(t), v) for t, v in zip(self.grid, values, strict=True)])

    def query_range(self, expr: str, start: datetime, end: datetime, step_s: int) -> list[Series]:
        self.exprs.append(expr)
        if "envoy_http_downstream_rq_xx" in expr:
            return [self._s({}, [0.0, 0.25, math.nan, math.nan])] if self.shed else []
        if "histogram_quantile(0.99" in expr and "callee" in expr:
            return [
                self._s({"callee": "hipstershop.CartService"}, [10.0, 11.0, 12.0, 13.0]),
                self._s({"callee": "hipstershop.CheckoutService"}, [1.0] * ROWS),  # traced: ignored
            ]
        if "histogram_quantile(0.99" in expr:
            return [
                self._s({"service_name": "frontend"}, [40.0, 41.0, math.nan, math.nan]),  # gap → ffill
                self._s({"service_name": "cartservice"}, [999.0] * ROWS),  # untraced: ignored
            ]
        if "traces_span_metrics_calls_total" in expr and "* 120" in expr and "STATUS_CODE" not in expr:
            if "callee" in expr:  # calls per 2 m window (ADR-027), untraced callee via client spans
                return [
                    self._s({"callee": "hipstershop.CartService"}, [600.0, 610.0, 620.0, 630.0]),
                    self._s({"callee": "hipstershop.CheckoutService"}, [1.0] * ROWS),  # traced: ignored
                ]
            return [
                self._s({"service_name": "frontend"}, [672.0, 680.0, math.nan, math.nan]),
                self._s({"service_name": "checkoutservice"}, [20.0] * ROWS),
                self._s({"service_name": "cartservice"}, [999.0] * ROWS),  # untraced: ignored
            ]
        if "STATUS_CODE_ERROR" in expr:
            # Prometheus semantics: the plain ratio has no sample while there are no errors; the
            # zero-filled form `(err or all * 0) / all` has 0 there (and only checkoutservice has
            # traffic without any error in this window).
            quiet = 0.0 if " or " in expr and "* 0) /" in expr else math.nan
            if "callee" in expr:
                return [self._s({"callee": "hipstershop.CartService"}, [quiet, quiet, 0.1, 0.2])]
            return [
                self._s({"service_name": "frontend"}, [quiet, quiet, quiet, 0.005]),
                self._s({"service_name": "checkoutservice"}, [quiet] * ROWS),
            ]
        return []


@pytest.mark.parametrize("shed", [True, False])
def test_build_slo_all(shed: bool) -> None:
    prom = FakeProm(shed)
    builder = FeatureMatrixBuilder(prom)  # type: ignore[arg-type]
    builder.slo_window = "2m"
    df = builder.build_slo_all(T0, T0 + timedelta(seconds=STEP * (ROWS - 1)), step_s=STEP)
    last = df.iloc[-1]
    assert last["frontend_latency-99"] == 41.0  # forward-filled over the gap
    assert last["frontend_error"] == 0.005
    assert last["cartservice_latency-99"] == 13.0  # untraced → callers' client spans
    assert last["cartservice_error"] == 0.2
    assert last["checkoutservice_latency-99"] != 1.0  # traced callee: client view not used
    assert math.isnan(last["checkoutservice_latency-99"])  # no data stays NaN (not 0)
    assert math.isnan(last["redis-cart_error"])  # no traffic at all: NaN ("no data")
    assert last["checkoutservice_error"] == 0.0  # traffic without errors: 0, not NaN
    assert df["frontend_error"].tolist()[:3] == [0.0, 0.0, 0.0]  # not NaN before the first error
    assert df["cartservice_error"].tolist()[:2] == [0.0, 0.0]
    err_exprs = [e for e in prom.exprs if "STATUS_CODE_ERROR" in e]
    assert len(err_exprs) == 2 and all(" or " in e and "* 0) /" in e for e in err_exprs)
    # calls per SLO window (ADR-027): rate x 120 s, same span kind / callee logic as the error ratio
    assert last["frontend_calls"] == 680.0  # forward-filled over the gap
    assert last["checkoutservice_calls"] == 20.0  # traced: server spans, not the callers' view
    assert last["cartservice_calls"] == 630.0  # untraced: callers' client spans
    assert math.isnan(last["redis-cart_calls"])
    calls_exprs = [e for e in prom.exprs if "* 120" in e]
    assert len(calls_exprs) == 2 and not any("STATUS_CODE_ERROR" in e for e in calls_exprs)
    if shed:
        assert last["shed_rate_429"] == 0.25  # forward-filled over the gap
    else:
        assert math.isnan(last["shed_rate_429"])  # proxy not scraped: not measured
    assert all("[2m]" in e for e in prom.exprs)  # every series uses the SLO rate window


def test_verify_crash_looping_before_is_not_collateral() -> None:
    # cartservice had no data before (crash-looping); after the restart it is back but still slow
    slow_cart = {**HEALTHY, "cartservice": (30.0, 0.0)}
    chk, _, _ = checker([slow_cart, slow_cart, slow_cart])
    before = checker([{"frontend": (300.0, 0.0), "checkoutservice": (90.0, 0.0)}])[0].measure(BASE, 1)
    assert "cartservice" in before.no_data
    r = chk.verify(BASE, before, seq0=2, action_id="act_1")
    assert r.collateral == [] and r.passed


def test_verify_service_going_silent_is_collateral() -> None:
    silent = {"frontend": (40.0, 0.0), "cartservice": (15.0, 0.0)}  # checkoutservice: no data
    chk, _, _ = checker([HEALTHY, silent, HEALTHY])
    before = checker([{**HEALTHY, "frontend": (300.0, 0.0)}])[0].measure(BASE, 1)
    r = chk.verify(BASE, before, seq0=2, action_id="act_1")
    assert r.collateral == ["checkoutservice"] and not r.passed


def test_nan_error_with_valid_p99_is_judged_on_latency() -> None:
    """A service with p99 samples but no error sample (no error series) is measured, not `no_data`,
    and healthy when fast; with NaN p99 and a measured 0.0 error it is healthy as well."""
    nan = math.nan
    chk, _, _ = checker(
        [{"frontend": (40.0, nan), "cartservice": (nan, 0.0), "checkoutservice": (90.0, nan)}]
    )
    m = chk.measure(BASE, seq=1)
    assert m.passed and m.unhealthy == []
    assert "frontend" not in m.no_data and "cartservice" not in m.no_data
    assert "frontend" not in m.error_rate and m.error_rate["cartservice"] == 0.0
    chk, _, _ = checker(
        [{"frontend": (61.0, nan), "cartservice": (15.0, 0.0), "checkoutservice": (90.0, 0.0)}]
    )
    assert chk.measure(BASE, seq=1).unhealthy == ["frontend"]  # still judged on latency


# ---------------------------------------------------------------------------- series (ADR-025)

SLOW = {**HEALTHY, "frontend": (70.0, 0.0)}  # 70 > max(1.2·50, 50 + 10)
FAULT_BEFORE: Sample = {"frontend": (300.0, 0.0), "cartservice": (15.0, 0.0), "checkoutservice": (90.0, 0.0)}


def series_checker(samples: list[Sample]) -> tuple[SloChecker, FakeClock, ScriptedSource]:
    return checker(samples, cfg=CFG)


def test_stand_policy_verification_window() -> None:
    assert (CFG.t_wait_seconds, CFG.checks, CFG.check_interval_seconds) == (120, 3, 20)
    assert CFG.verify_window_seconds == 240 and CFG.max_verify_checks == 13
    assert CFG.p99_floor_ms == 10
    assert LEGACY.verify_window == 40 and LEGACY.max_verify_checks == 3
    with pytest.raises(ValueError, match="shorter than one series"):
        PolicyConfig.model_validate(CFG.model_dump() | {"verify_window_seconds": 30})


def test_series_success_after_a_transient_tail() -> None:
    chk, clock, _ = series_checker([SLOW, SLOW, HEALTHY, HEALTHY, HEALTHY, HEALTHY])
    before = checker([FAULT_BEFORE])[0].measure(BASE, 1)
    r = chk.verify(BASE, before, seq0=2, action_id="act_1")
    tw, step = CFG.t_wait_seconds, CFG.check_interval_seconds
    assert r.passed and not r.timed_out and r.collateral == []
    assert [c.seq for c in r.checks] == [2, 3, 4, 5, 6]  # early stop: the 6th sample is never read
    assert clock.sleeps == [tw, step, step, step, step]
    assert [c.passed for c in r.checks] == [False, False, True, True, True]
    assert [c.series for c in r.checks] == [False, False, True, True, True]
    assert r.t_recovered == r.checks[2].t == T0 + timedelta(seconds=tw + 2 * step)  # 3rd check
    assert r.t_confirmed == r.checks[4].t == T0 + timedelta(seconds=tw + 4 * step)  # 5th check
    assert r.series == r.checks[2:]


def test_series_window_exhausted_is_a_failure() -> None:
    n = CFG.max_verify_checks
    samples = [HEALTHY, HEALTHY, SLOW] * 5  # never three in a row
    chk, clock, _ = series_checker(samples)
    before = checker([FAULT_BEFORE])[0].measure(BASE, 1)
    r = chk.verify(BASE, before, seq0=2, action_id="act_1")
    assert not r.passed and not r.timed_out and r.t_recovered is None and r.t_confirmed is None
    assert len(r.checks) == n == 13
    tw, step = CFG.t_wait_seconds, CFG.check_interval_seconds
    assert r.checks[-1].t == T0 + timedelta(seconds=tw + CFG.verify_window)  # window = 240 s after T_wait
    assert clock.sleeps == [tw] + [step] * (n - 1)
    assert [c.series for c in r.checks] == [False] * (n - 3) + [True] * 3  # the last M are judged


def test_regression_only_in_the_transient_tail_is_not_collateral() -> None:
    hurt_slow = {**SLOW, "checkoutservice": (200.0, 0.0)}  # 200 > max(120, 110): regressed
    chk, _, _ = series_checker([hurt_slow, hurt_slow, HEALTHY, HEALTHY, HEALTHY])
    before = checker([FAULT_BEFORE])[0].measure(BASE, 1)
    r = chk.verify(BASE, before, seq0=2, action_id="act_1")
    assert r.passed and r.collateral == []
    assert r.checks[0].unhealthy == ["checkoutservice", "frontend"] and not r.checks[0].series


def test_regression_in_the_final_series_is_collateral() -> None:
    hurt = {**HEALTHY, "checkoutservice": (200.0, 0.0)}  # frontend fine, a healthy service regressed
    chk, _, _ = series_checker([SLOW] * 10 + [hurt] * 3)
    before = checker([FAULT_BEFORE])[0].measure(BASE, 1)
    r = chk.verify(BASE, before, seq0=2, action_id="act_1")
    assert all(c.passed for c in r.checks[-3:])  # frontend healthy in the series …
    assert not r.passed and r.collateral == ["checkoutservice"]  # … but the regression persists (U2)
    assert len(r.checks) == 13


def test_passing_checks_with_regression_keep_polling() -> None:
    hurt = {**HEALTHY, "checkoutservice": (200.0, 0.0)}
    chk, _, _ = series_checker([hurt, HEALTHY, HEALTHY, HEALTHY])
    before = checker([FAULT_BEFORE])[0].measure(BASE, 1)
    r = chk.verify(BASE, before, seq0=2, action_id="act_1")
    assert r.passed and r.collateral == [] and len(r.checks) == 4
    assert r.t_recovered == r.checks[1].t and [c.series for c in r.checks] == [False, True, True, True]


def test_series_stops_at_the_deadline() -> None:
    chk, clock, src = series_checker([SLOW, HEALTHY, HEALTHY, HEALTHY])
    before = checker([FAULT_BEFORE])[0].measure(BASE, 1)
    tw, step = CFG.t_wait_seconds, CFG.check_interval_seconds
    deadline = T0 + timedelta(seconds=tw + 2 * step + 5)  # the 4th check (tw + 3·step) is past it
    r = chk.verify(BASE, before, seq0=2, action_id="act_1", deadline=deadline)
    assert not r.passed and r.timed_out and r.t_recovered is None
    assert len(r.checks) == 3 and len(src.samples) == 1
    assert clock.now == deadline and clock.sleeps == [tw, step, step, 5.0]
    assert [c.series for c in r.checks] == [True, True, True]  # the last M measured
    # a deadline before the first check: nothing measured, the checker waits until the deadline
    chk, clock, _ = series_checker([HEALTHY])
    r = chk.verify(BASE, before, seq0=2, action_id=None, deadline=T0 + timedelta(seconds=30))
    assert r.timed_out and r.checks == [] and r.collateral == [] and clock.sleeps == [30.0]


def test_p99_floor_ignores_jitter_of_fast_services() -> None:
    """Smoke 06.10 (ADR-025): shippingservice 6.4 vs 1.75 ms, adservice 11.2 vs 2.19 ms base."""
    base = BASE.model_copy(
        update={"p99_ms": {**BASE.p99_ms, "shippingservice": 1.75, "adservice": 2.19, "cartservice": 2.5}}
    )
    sample: Sample = {
        **HEALTHY,
        "shippingservice": (6.4, 0.0),
        "adservice": (11.2, 0.0),
        "cartservice": (73.0, 0.0),  # a real fault: far above the floor
    }
    with_floor = checker([sample], cfg=CFG)[0].measure(base, 1)
    assert with_floor.unhealthy == ["cartservice"]
    without = checker([sample])[0].measure(base, 1)  # LEGACY: no floor
    assert without.unhealthy == ["adservice", "cartservice", "shippingservice"]
    # frontend at base 50 ms: bound max(60, 60) = 60 ms; at base 28 ms the floor dominates (38 ms)
    assert CFG.p99_bound(50.0) == 60.0 and CFG.p99_bound(28.0) == 38.0 and CFG.p99_bound(100.0) == 120.0


def test_recheck_without_t_wait_as_before_checks() -> None:
    """ADR-026: the re-check after a rollback overrides T_wait (0) and the kind ("before")."""
    chk, clock, _ = series_checker([HEALTHY, HEALTHY, HEALTHY])
    before = checker([FAULT_BEFORE])[0].measure(BASE, 1)
    r = chk.verify(BASE, before, seq0=2, action_id=None, t_wait_seconds=0, kind="before")
    step = CFG.check_interval_seconds
    assert r.passed and clock.sleeps == [0, step, step]
    assert {c.kind for c in r.checks} == {"before"} and {c.action_id for c in r.checks} == {None}
    assert r.t_recovered == T0 and r.t_confirmed == T0 + timedelta(seconds=2 * step)


# ---------------------------------------------------------------------------- sparse services (ADR-027)

Counted = dict[str, tuple[float, float, float]]  # service -> (p99 ms, error ratio, calls per 2 m window)


class CountedSource:
    """`build_slo_all` with `{service}_calls` columns (the builder since ADR-027)."""

    def __init__(self, samples: list[Counted]) -> None:
        self.samples = list(samples)

    def build_slo_all(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        row: dict[str, float] = {"time": end.timestamp(), "shed_rate_429": 0.0}
        for svc, (p99, err, calls) in self.samples.pop(0).items():
            row[f"{svc}_latency-99"] = p99
            row[f"{svc}_error"] = err
            row[f"{svc}_calls"] = calls
        return pd.DataFrame([row])


def counted(samples: list[Counted], cfg: PolicyConfig = CFG) -> tuple[SloChecker, FakeClock]:
    clock = FakeClock()
    return SloChecker(CountedSource(samples), cfg, clock=clock, sleep=clock.sleep), clock


# smoke3 07.10.2026 baselines (run d `…mem_stress-checkoutservice-g-01`: checkout 28.85 ms)
SMOKE_BASE = BASE.model_copy(
    update={
        "p99_ms": {
            "frontend": 28.9,
            "checkoutservice": 28.85,
            "paymentservice": 1.0,
            "cartservice": 2.5,
        }
    }
)


def test_stand_policy_sparse_rule() -> None:
    assert (CFG.min_calls_per_window, CFG.min_failed_calls) == (60, 3)
    with pytest.raises(ValueError, match="min_calls_per_window"):
        PolicyConfig.model_validate(CFG.model_dump() | {"min_calls_per_window": -1})


def test_sparse_checkout_slow_is_not_judged_smoke3_run_d() -> None:
    """Run d: checkoutservice 128-140 ms vs base 28.85 ms on ~20 calls / 2 m → was unhealthy + U2."""
    before_sample: Counted = {
        "frontend": (32.4, 0.0309, 672.0),
        "checkoutservice": (8.0, 0.0, 20.0),
        "paymentservice": (1.0, 0.0, 20.0),
        "cartservice": (2.6, 0.0, 600.0),
    }
    after_sample: Counted = {
        **before_sample,
        "frontend": (30.0, 0.0, 672.0),
        "checkoutservice": (129.5, 0.0, 20.0),
    }
    chk, _ = counted([before_sample, after_sample])
    before = chk.measure(SMOKE_BASE, 1)
    after = chk.measure(SMOKE_BASE, 2, kind="verify", action_id="act_1")
    assert before.unhealthy == ["frontend"]  # 3.09 % errors: the frontend is always judged
    assert after.unhealthy == [] and after.passed
    assert after.insufficient_data == ["checkoutservice", "paymentservice"]
    assert after.calls["checkoutservice"] == 20.0 and after.p99_ms["checkoutservice"] == 129.5  # recorded
    assert regressed(before, after) == []  # no false U2
    # the same measurement without call counts (records before ADR-027) judged checkout regressed
    legacy, _, _ = checker(
        [{k: v[:2] for k, v in smp.items()} for smp in (before_sample, after_sample)], cfg=CFG
    )
    assert regressed(legacy.measure(SMOKE_BASE, 1), legacy.measure(SMOKE_BASE, 2)) == ["checkoutservice"]


def test_single_failed_call_of_a_sparse_service_smoke3_runs_b_c() -> None:
    """Run b: paymentservice 2.78 % (1 of ~36 calls) after the rollback; run c: 2.2-5.3 % on ~40 calls."""
    chk, _ = counted(
        [
            {"frontend": (30.0, 0.0018, 672.0), "paymentservice": (1.6, 0.0278, 36.0)},
            {"frontend": (19.2, 0.0035, 672.0), "paymentservice": (1.0, 0.0513, 39.0)},
        ]
    )
    for seq in (1, 2):
        m = chk.measure(SMOKE_BASE, seq)
        assert m.unhealthy == [] and m.insufficient_data == ["paymentservice"] and m.passed


def test_dense_service_error_needs_min_failed_calls() -> None:
    chk, _ = counted(
        [
            {"frontend": (25.0, 0.0, 672.0), "cartservice": (2.5, 0.02, 100.0)},  # 2 failed calls
            {"frontend": (25.0, 0.0, 672.0), "cartservice": (2.5, 0.03, 100.0)},  # 3 failed calls
            {"frontend": (25.0, 0.0, 672.0), "cartservice": (2.5, 0.009, 1000.0)},  # 9 failed, < 1 %
        ]
    )
    assert chk.measure(SMOKE_BASE, 1).unhealthy == []
    assert chk.measure(SMOKE_BASE, 2).unhealthy == ["cartservice"]
    assert chk.measure(SMOKE_BASE, 3).unhealthy == []  # the rate threshold still applies


def test_dense_service_latency_is_judged() -> None:
    chk, _ = counted([{"frontend": (25.0, 0.0, 672.0), "cartservice": (73.0, 0.0, 60.0)}])  # exactly 60
    m = chk.measure(SMOKE_BASE, 1)
    assert m.unhealthy == ["cartservice"] and m.insufficient_data == []


def test_frontend_is_always_judged_by_the_passport_criterion() -> None:
    chk, _ = counted(
        [
            {"frontend": (40.0, 0.0, 10.0)},  # few calls, p99 40 > max(1.2 x 28.9, 38.9)
            {"frontend": (25.0, 0.012, 100.0)},  # 1.2 failed calls, 1.2 % ≥ 1 %: unhealthy anyway
        ]
    )
    m = chk.measure(SMOKE_BASE, 1)
    assert m.unhealthy == ["frontend"] and m.insufficient_data == [] and not m.passed
    m = chk.measure(SMOKE_BASE, 2)
    assert m.unhealthy == ["frontend"] and not m.passed


def test_unjudged_before_is_not_collateral() -> None:
    """A service too sparse to judge before the action has no healthy reference (like `no_data`)."""
    chk, _ = counted(
        [
            {"frontend": (300.0, 0.0, 672.0), "cartservice": (2.5, 0.0, 30.0)},
            {"frontend": (25.0, 0.0, 672.0), "cartservice": (73.0, 0.0, 600.0)},
        ]
    )
    before = chk.measure(SMOKE_BASE, 1)
    after = chk.measure(SMOKE_BASE, 2)
    assert before.insufficient_data == ["cartservice"] and after.unhealthy == ["cartservice"]
    assert regressed(before, after) == []
