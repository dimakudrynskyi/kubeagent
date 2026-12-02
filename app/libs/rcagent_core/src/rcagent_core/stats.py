"""Statistics of EXPERIMENT_PROTOCOL.md §7, on plain numbers (no run records here).

- `mcnemar_exact(b, c)`: McNemar's test on the discordant pairs of a paired binary outcome
  (b = only A succeeded, c = only B succeeded), exact two-sided binomial variant:
  p = min(1, 2 * P(X <= min(b, c))), X ~ Bin(b + c, 1/2); 1.0 without discordant pairs.
- `wilcoxon_paired(a, b)`: Wilcoxon signed-rank test on pairs (scipy, exact distribution when
  scipy chooses it - small n without ties), plus the median of the differences a - b. Pairs with a
  zero difference are dropped by the test ("wilcox"); all differences zero → p = 1.
- `bootstrap_ci(items, stat)`: percentile bootstrap, 10 000 resamples with a fixed seed by default;
  `items` are resampled with replacement as units (runs, or (scenario, seq) blocks for paired
  statistics). Resamples where `stat` is undefined (NaN) are skipped; None when no item or no
  defined resample.
- `holm(pvalues)`: Holm's step-down adjustment over the non-None p-values of one family.
- `wilson_ci(k, n)`: Wilson score interval of a share k / n (95 % by default). Reported next to the
  bootstrap interval of a share: with n = 10 a share of 0 or 1 gives a degenerate bootstrap
  interval ([1; 1] for 10 / 10), while Wilson gives [0.72; 1.00] (decision of 2026-10-08).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import stats as sps

N_BOOT = 10_000
SEED = 42
CONF = 0.95


def share(values: Sequence[float]) -> float:
    """Mean of 0/1 values; NaN for an empty sequence."""
    return sum(values) / len(values) if values else math.nan


def median(values: Sequence[float]) -> float:
    """Median; NaN for an empty sequence."""
    return float(statistics.median(values)) if values else math.nan


def mcnemar_exact(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    return float(min(1.0, 2.0 * sps.binom.cdf(min(b, c), n, 0.5)))


@dataclass(frozen=True)
class WilcoxonResult:
    n: int  # pairs
    statistic: float | None
    p: float
    median_diff: float  # median of a - b


def wilcoxon_paired(a: Sequence[float], b: Sequence[float]) -> WilcoxonResult | None:
    if len(a) != len(b):
        raise ValueError(f"wilcoxon_paired needs pairs: {len(a)} vs {len(b)} values")
    if not a:
        return None
    diffs = [x - y for x, y in zip(a, b, strict=True)]
    med = float(statistics.median(diffs))
    if all(d == 0 for d in diffs):
        return WilcoxonResult(n=len(diffs), statistic=None, p=1.0, median_diff=med)
    res = sps.wilcoxon(diffs)
    return WilcoxonResult(n=len(diffs), statistic=float(res.statistic), p=float(res.pvalue), median_diff=med)


def bootstrap_ci[T](
    items: Sequence[T],
    stat: Callable[[list[T]], float],
    *,
    n_boot: int = N_BOOT,
    seed: int = SEED,
    conf: float = CONF,
) -> tuple[float, float] | None:
    if not items:
        return None
    rng = np.random.default_rng(seed)
    n = len(items)
    values: list[float] = []
    for _ in range(n_boot):
        idx = rng.integers(0, n, size=n)
        v = stat([items[i] for i in idx])
        if not math.isnan(v):
            values.append(v)
    if not values:
        return None
    alpha = (1.0 - conf) / 2.0
    lo, hi = np.quantile(values, [alpha, 1.0 - alpha])
    return float(lo), float(hi)


def holm(pvalues: Sequence[float | None]) -> list[float | None]:
    present = sorted((p, i) for i, p in enumerate(pvalues) if p is not None)
    m = len(present)
    out: list[Any] = [None] * len(pvalues)
    running = 0.0
    for rank, (p, i) in enumerate(present):
        running = max(running, min(1.0, (m - rank) * p))
        out[i] = running
    return out


def wilson_ci(k: int, n: int, *, conf: float = CONF) -> tuple[float, float] | None:
    if n == 0:
        return None
    z = float(sps.norm.ppf(1.0 - (1.0 - conf) / 2.0))
    p = k / n
    den = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)
