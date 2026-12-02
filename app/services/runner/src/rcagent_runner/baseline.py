"""Healthy reference and health checks around an incident."""

from __future__ import annotations

import json
import math
import statistics
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from rcagent_core.catalog import SERVICE_NAMES
from rcagent_core.features import FeatureMatrixBuilder
from rcagent_core.logging import get_logger
from rcagent_core.schemas import Baseline

log = get_logger(__name__)


@dataclass
class Stability:
    """Is the baseline window free of fault residue? Judged on the user-facing p99 series."""

    stable: bool
    median_ms: float
    max_ms: float
    spread_ratio: float  # (p90 - p10) / median
    reason: str


SPIKE_FACTOR = 10.0  # a window whose max exceeds 10 x its median holds fault residue (smoke2)


def assess_stability(
    p99_series: Iterable[float],
    max_outlier_share: float = 0.3,
    max_trend_ratio: float = 2.0,
    spike_factor: float = SPIKE_FACTOR,
) -> Stability:
    """Fault residue shows up as a block of samples far above the window median, as a strong
    trend between the first and the last third of the window, or as a single spike far above the
    median (max > `spike_factor` x median; smoke2 06.10.2026: max 9634 ms passed the other rules);
    healthy noise is sparse spikes of a few x."""
    raw = [float(v) for v in p99_series if not math.isnan(float(v))]
    if len(raw) < 5:
        return Stability(False, 0.0, 0.0, 0.0, "too few samples")
    median = statistics.median(raw)
    if median <= 0:
        return Stability(False, median, max(raw), 0.0, "zero median")
    outlier_share = sum(1 for v in raw if v > 2 * median) / len(raw)
    third = max(1, len(raw) // 3)
    first, last = statistics.median(raw[:third]), statistics.median(raw[-third:])
    trend = max(first, last) / max(min(first, last), 1e-9)
    spread = (sorted(raw)[int(0.9 * (len(raw) - 1))] - sorted(raw)[int(0.1 * (len(raw) - 1))]) / median
    if max(raw) > spike_factor * median:
        return Stability(
            False,
            median,
            max(raw),
            spread,
            f"spike {max(raw):.0f} ms > {spike_factor:g}x median {median:.0f} ms",
        )
    if outlier_share > max_outlier_share:
        return Stability(False, median, max(raw), spread, f"{outlier_share:.0%} of samples > 2x median")
    if trend > max_trend_ratio:
        return Stability(
            False, median, max(raw), spread, f"trend {first:.0f} -> {last:.0f} ms between window thirds"
        )
    return Stability(True, median, max(raw), spread, "ok")


# Percentile of the per-step p99 series taken as the baseline p99 (ADR-019).
P99_PERCENTILE = 90.0


def measure_baseline(
    builder: FeatureMatrixBuilder, end: datetime | None = None, minutes: int = 5, service: str = "frontend"
) -> tuple[Baseline, Stability]:
    """Per-service baseline p99 (ms; `P99_PERCENTILE` of the per-step series) and mean error rate
    over the last `minutes`; frontend rps;
    plus a stability verdict for the user-facing service (fault residue → unstable).

    p99 sources (Stage 3, records from 06.10.2026 on): every service's p99 is folded from the SLO
    series the SLO checker measures (`build_slo_all`, the builder's `slo_window` = the detector's
    2 m rate window), so the brain's "unhealthy" test (p99 > 1.2 x base) compares like with like.
    The user-facing `service` keeps its value from `build_slo` exactly as before (the detector gate
    and the health check read that series). A service without samples in the window (NaN) falls back
    to the 1 m feature-matrix series, as all non-frontend services did in Stage 2 records.
    Error rates stay the feature-matrix means.
    """
    end = (end or datetime.now(UTC)).replace(microsecond=0)
    start = end - timedelta(minutes=minutes)
    m = builder.build(start, end)
    slo = builder.build_slo(start, end)
    slo_all = builder.build_slo_all(start, end)
    # Upper envelope of healthy noise, not its centre (ADR-019): at ~5 rps the 15 s p99 series of a
    # healthy frontend has median ~29 ms but p90 ~47 ms; a gate at 1.2 x median fires on 60 % of
    # healthy samples, at 1.2 x p90 on 14 % (calibration 06.10.2026, results/raw/stand/gate-replay-*).
    q = P99_PERCENTILE / 100
    p99: dict[str, float] = {}
    for s in SERVICE_NAMES:
        col = f"{s}_latency-99"
        value = float(slo_all[col].quantile(q)) if col in slo_all else math.nan
        p99[s] = value if not math.isnan(value) else float(m[col].quantile(q))
    # The gate and the health check compare against the SLO series (2 m rate window), so the SLO
    # service's base must come from that same series: the 1 m feature-matrix series is noisier and
    # inflated the threshold to 1.2 x 84.8 ms in calibration 2 (06.10.2026).
    p99[service] = float(slo[f"{service}_latency-99"].quantile(q))
    err = {s: float(m[f"{s}_error"].mean()) for s in SERVICE_NAMES}
    rps = {service: float(slo[f"{service}_rps"].mean())}
    stability = assess_stability(slo[f"{service}_latency-99"].tolist())
    if float(slo[f"{service}_error"].mean()) >= 0.01:
        stability = Stability(
            False, stability.median_ms, stability.max_ms, stability.spread_ratio, "error rate >= 1%"
        )
    return Baseline(
        t_from=start, t_to=end, p99_ms=p99, error_rate=err, rps=rps, p99_statistic=f"p{P99_PERCENTILE:g}"
    ), stability


def measure_stable_baseline(
    builder: FeatureMatrixBuilder,
    *,
    minutes: int = 5,
    attempts: int = 6,
    retry_seconds: int = 60,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] | None = None,
) -> tuple[Baseline, list[str]]:
    """Measure the baseline, re-measuring every `retry_seconds` while the window carries fault residue."""
    clock = clock or (lambda: datetime.now(UTC))
    notes: list[str] = []
    for attempt in range(1, attempts + 1):
        baseline, st = measure_baseline(builder, end=clock(), minutes=minutes)
        log.info(
            "baseline_measured",
            attempt=attempt,
            stable=st.stable,
            median_ms=round(st.median_ms, 1),
            max_ms=round(st.max_ms, 1),
            reason=st.reason,
        )
        if st.stable:
            return baseline, notes
        notes.append(f"baseline attempt {attempt}: unstable ({st.reason}); waiting {retry_seconds}s")
        if attempt < attempts:
            sleep(retry_seconds)
    raise RuntimeError(f"baseline never stabilised after {attempts} attempts: {notes[-1]}")


class BaselineRejectedError(RuntimeError):
    """No plausible baseline could be measured (fault residue, implausible frontend p99)."""


DEFAULT_P99_MAX_MS = 200.0
DEFAULT_MAX_FACTOR = 2.0
CALIBRATION_GLOB = "detector-calibration-*.json"


def _calibrations_newest_first(stand_dir: Path) -> list[tuple[Path, float]]:
    """(file, baseline_p99_ms) of every readable calibration with a positive baseline, newest first
    by the `t_start` recorded inside the file (fallback: file mtime)."""
    out: list[tuple[datetime, Path, float]] = []
    for path in stand_dir.glob(CALIBRATION_GLOB) if stand_dir.exists() else []:
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        ref = data.get("baseline_p99_ms") if isinstance(data, dict) else None
        if not (isinstance(ref, int | float) and ref > 0):
            continue
        t: datetime | None = None
        if isinstance(data.get("t_start"), str):
            try:
                t = datetime.fromisoformat(data["t_start"])
            except ValueError:
                t = None
        if t is None:
            t = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        elif t.tzinfo is None:
            t = t.replace(tzinfo=UTC)
        out.append((t, path, float(ref)))
    out.sort(key=lambda x: (x[0], x[1].name), reverse=True)
    return [(p, r) for _, p, r in out]


def baseline_p99_limit(
    stand_dir: Path,
    configured_max_ms: float = DEFAULT_P99_MAX_MS,
    max_factor: float = DEFAULT_MAX_FACTOR,
) -> tuple[float, str]:
    """(plausible upper bound of the baseline frontend p99 in ms, where it came from).

    min(`max_factor` x the latest detector calibration's `baseline_p99_ms`, `configured_max_ms`) when
    a calibration file records one (ADR-027, owner decision 07.10.2026: experiment.yaml
    `baseline_frontend_max_factor` 2.0 → 2 x 28.5 = 57 ms today; smoke3 run d measured a 70 ms
    baseline from a window with 60-76 ms bumps); else `configured_max_ms` (experiment.yaml
    `baseline_frontend_p99_max_ms`, the absolute cap, 200 ms). "Latest" = the calibration with the
    newest `t_start` inside the file (file mtime when it has none) — never the file-name order:
    `detector-calibration-adr020-45s-…` sorts after every `detector-calibration-<stamp>` file. Before
    ADR-027 the bound was max(3 x calibration, 200 ms), i.e. 200 ms on this stand."""
    for path, ref in _calibrations_newest_first(stand_dir):
        relative = max_factor * ref
        if relative >= configured_max_ms:
            return configured_max_ms, f"cap experiment.yaml baseline_frontend_p99_max_ms ({path.name})"
        return relative, f"{max_factor:g} x {ref:.1f} ms ({path.name})"
    return configured_max_ms, "experiment.yaml baseline_frontend_p99_max_ms"


@dataclass
class HealthConfig:
    # consecutive healthy checks after the rollout settle before the stand counts as healthy; 5 since
    # ADR-027 (smoke3 run c: healthy after 3 checks / 40 s, then frontend p99 10 s 25 s later)
    checks: int = 5
    interval_seconds: int = 20
    timeout_seconds: int = (
        600  # ADR-027 (smoke4): 300 s was too tight for 5 checks after a crash-looping rollout
    )
    p99_factor: float = 1.2
    error_rate: float = 0.01
    service: str = "frontend"


@dataclass
class HealthResult:
    healthy: bool
    elapsed_s: float
    samples: list[tuple[float, float, bool]]  # (p99_ms, error_rate, ok)


def is_healthy_sample(p99_ms: float, error_rate: float, base_p99_ms: float, cfg: HealthConfig) -> bool:
    return p99_ms <= cfg.p99_factor * base_p99_ms and error_rate < cfg.error_rate


def wait_healthy(
    builder: FeatureMatrixBuilder,
    baseline: Baseline,
    cfg: HealthConfig,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> HealthResult:
    """`cfg.checks` consecutive healthy samples of the user-facing service, or timeout."""
    clock = clock or (lambda: datetime.now(UTC))
    t0 = clock()
    base = baseline.p99_ms.get(cfg.service, 0.0)
    samples: list[tuple[float, float, bool]] = []
    streak = 0
    while True:
        now = clock()
        slo = builder.build_slo(now - timedelta(seconds=45), now)
        row = slo.iloc[-1]
        p99 = float(row[f"{cfg.service}_latency-99"])
        err = float(row[f"{cfg.service}_error"])
        ok = is_healthy_sample(p99, err, base, cfg)
        samples.append((p99, err, ok))
        streak = streak + 1 if ok else 0
        log.info("health_check", p99_ms=round(p99, 1), error_rate=round(err, 4), ok=ok, streak=streak)
        elapsed = (now - t0).total_seconds()
        if streak >= cfg.checks:
            return HealthResult(True, elapsed, samples)
        if elapsed >= cfg.timeout_seconds:
            return HealthResult(False, elapsed, samples)
        sleep(cfg.interval_seconds)
