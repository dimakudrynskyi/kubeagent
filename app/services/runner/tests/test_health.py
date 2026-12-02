from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import pandas as pd

from rcagent_core.catalog import SERVICE_NAMES
from rcagent_core.schemas import Baseline
from rcagent_runner.baseline import (
    HealthConfig,
    assess_stability,
    is_healthy_sample,
    measure_baseline,
    wait_healthy,
)

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


class FakeBuilder:
    """Returns a scripted sequence of (p99, err) SLO samples."""

    def __init__(self, samples: list[tuple[float, float]]) -> None:
        self.samples = list(samples)

    def build_slo(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        p99, err = self.samples.pop(0) if self.samples else (100.0, 0.0)
        return pd.DataFrame(
            {"time": [0], "frontend_latency-99": [p99], "frontend_error": [err], "frontend_rps": [5.0]}
        )


class FakeClock:
    def __init__(self) -> None:
        self.t = T0

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


def test_is_healthy_sample() -> None:
    cfg = HealthConfig()
    assert is_healthy_sample(110.0, 0.001, 100.0, cfg)
    assert not is_healthy_sample(130.0, 0.0, 100.0, cfg)
    assert not is_healthy_sample(100.0, 0.02, 100.0, cfg)


def test_wait_healthy_requires_consecutive_ok_samples() -> None:
    base = Baseline(t_from=T0, t_to=T0, p99_ms={"frontend": 100.0}, error_rate={}, rps={})
    clock = FakeClock()
    builder = FakeBuilder(
        [(300.0, 0.0), (105.0, 0.0), (105.0, 0.0), (200.0, 0.0), (90.0, 0.0), (95.0, 0.0), (99.0, 0.0)]
    )
    cfg = HealthConfig(checks=3, interval_seconds=20)
    res = wait_healthy(builder, base, cfg, clock=clock.now, sleep=clock.sleep)  # type: ignore[arg-type]
    assert res.healthy
    assert [ok for _, _, ok in res.samples] == [False, True, True, False, True, True, True]
    assert res.elapsed_s == 6 * 20


def test_wait_healthy_default_five_checks_catches_a_relapse() -> None:
    """smoke3 run c (ADR-027): 3 healthy checks (40 s), then frontend p99 10 s 25 s later. With the
    default of 5 consecutive checks the relapse resets the streak instead of ending the cleanup."""
    base = Baseline(t_from=T0, t_to=T0, p99_ms={"frontend": 26.8}, error_rate={}, rps={})
    clock = FakeClock()
    ok = (20.0, 0.0)
    builder = FakeBuilder([ok, ok, ok, (10000.0, 0.0106), ok, ok, ok, ok, ok])
    res = wait_healthy(builder, base, HealthConfig(interval_seconds=20), clock=clock.now, sleep=clock.sleep)  # type: ignore[arg-type]
    assert res.healthy
    assert [s[2] for s in res.samples] == [True, True, True, False, True, True, True, True, True]
    assert res.elapsed_s == 8 * 20


def test_wait_healthy_times_out() -> None:
    base = Baseline(t_from=T0, t_to=T0, p99_ms={"frontend": 100.0}, error_rate={}, rps={})
    clock = FakeClock()
    builder = FakeBuilder([(500.0, 0.0)] * 50)
    res = wait_healthy(
        builder,
        base,
        HealthConfig(interval_seconds=20, timeout_seconds=60),
        clock=clock.now,
        sleep=clock.sleep,
    )  # type: ignore[arg-type]
    assert not res.healthy and res.elapsed_s >= 60


def test_assess_stability_detects_fault_residue() -> None:
    clean = [24.0 + (i % 3) * 0.3 for i in range(21)]
    assert assess_stability(clean).stable
    residue = [9900.0] * 12 + [24.0] * 9  # the smoke run of 04.10: previous fault still in the window
    st = assess_stability(residue)
    assert not st.stable and "trend" in st.reason
    tail = [24.0] * 14 + [300.0] * 7  # fault arrives at the end of the window → block of outliers + trend
    assert not assess_stability(tail).stable
    spiky = [24.0, 24.5, 70.0, 24.1, 24.3, 45.0, 24.2, 24.4, 24.0, 24.6, 24.3, 24.1, 60.0, 24.2, 24.4]
    assert assess_stability(spiky).stable  # sparse healthy spikes (≤30% above 2x) are fine
    assert not assess_stability([24.0, 25.0]).stable  # too few samples


class EnvelopeBuilder:
    """Healthy frontend p99 series with the real stand's shape: mostly ~25 ms, a few benign 40-60 ms blips."""

    SERIES: ClassVar[list[float]] = [22.0, 24.0, 25.0, 23.0, 58.0, 26.0, 24.0, 41.0, 25.0, 23.0]

    def build(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        n = len(self.SERIES)
        data: dict[str, Any] = {"time": [int(start.timestamp()) + i * step_s for i in range(n)]}
        for svc in SERVICE_NAMES:
            data[f"{svc}_latency-99"] = [
                v * 2 for v in self.SERIES
            ]  # noisier 1 m series of the feature matrix
            data[f"{svc}_error"] = [0.0] * n
        return pd.DataFrame(data)

    def build_slo(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        n = len(self.SERIES)
        return pd.DataFrame(
            {
                "time": [0] * n,
                "frontend_latency-99": self.SERIES,
                "frontend_error": [0.0] * n,
                "frontend_rps": [5.0] * n,
            }
        )

    def build_slo_all(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        """2 m SLO series of every service; adservice has no samples (NaN)."""
        n = len(self.SERIES)
        data: dict[str, Any] = {"time": [0] * n}
        for svc in SERVICE_NAMES:
            # frontend deliberately differs from build_slo: the baseline must keep build_slo's value
            factor = 3.0 if svc == "frontend" else 1.0
            data[f"{svc}_latency-99"] = (
                [float("nan")] * n if svc == "adservice" else [v * factor for v in self.SERIES]
            )
            data[f"{svc}_error"] = [0.0] * n
        data["shed_rate_429"] = [float("nan")] * n
        return pd.DataFrame(data)


def test_baseline_p99_is_the_p90_envelope_not_the_median() -> None:
    """ADR-019: the gate threshold 1.2 x baseline must sit above benign blips of the healthy series."""
    base, st = measure_baseline(EnvelopeBuilder(), end=T0, minutes=5)  # type: ignore[arg-type]
    assert base.p99_statistic == "p90"
    assert 40.0 < base.p99_ms["frontend"] < 60.0  # p90 of build_slo (median would be ~24.5)
    assert st.stable


def test_baseline_p99_of_every_service_comes_from_the_slo_series() -> None:
    """Stage 3: non-frontend p99 = p90 of the 2 m SLO series (`build_slo_all`), the series the SLO
    checker compares against; no samples → the 1 m feature-matrix series; frontend unchanged."""
    builder = EnvelopeBuilder()
    base, _ = measure_baseline(builder, end=T0, minutes=5)  # type: ignore[arg-type]
    slo_p90 = float(pd.Series(EnvelopeBuilder.SERIES).quantile(0.9))
    assert base.p99_ms["cartservice"] == slo_p90  # not 2 x (the feature-matrix series)
    assert base.p99_ms["adservice"] == 2 * slo_p90  # fallback: feature matrix
    assert base.p99_ms["frontend"] == slo_p90  # build_slo, not build_slo_all (3 x)
    assert set(base.p99_ms) == set(SERVICE_NAMES)
