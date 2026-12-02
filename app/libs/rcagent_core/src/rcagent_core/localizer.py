"""BARO localizer: RobustScorer over the incident window, folded to a service ranking.

BARO (`baro.root_cause_analysis.robust_scorer`) splits the matrix at the change-point row, fits a
RobustScaler per column on the normal part and scores the anomalous part by its maximum robust
z-score; columns are ranked by that score. We apply exactly that formula, with one deliberate change:
BARO's preprocess drops every column that is *constant in the normal part*, which on a live stand
removes the only evidence of error-type faults (healthy error counts are exactly 0; observed 04.10:
bad_deploy-frontend with 230 errors/min ranked 10th because `frontend_error` was dropped). Here a
column is dropped only when it is constant in both parts; a column constant in the normal part gets
RobustScaler's own fallback (scale = 1 → score = raw deviation), i.e. what BARO itself computes for
such a column whenever the healthy series carries the slightest noise. The original `robust_scorer`
ranking is kept in `column_ranks_baro` for comparison.

Second deliberate change (ADR-017): the robust scale of a column is floored at a per-metric
resolution (`SCALE_FLOORS`). RobustScaler divides by the inter-quartile range of the healthy part;
on a live stand an idle service's p99 or a stable container's memory has an IQR of a few hundredths
of a unit, so a benign 40 ms blip scores in the thousands and outranks the real fault (observed
05.10.2026: `currencyservice_latency-client-99` score 4895 ranked first in a `mem_stress` run whose
true target scored 287). The floor is the smallest change the metric can meaningfully resolve
(1 ms, 1 MiB, 0.5 % of the CPU limit, 1 error/min, 1 restart); a column whose healthy IQR already
exceeds the floor is scored exactly as BARO scores it.
Service rank = first occurrence of the service prefix among ranked columns (RCAEval convention).
"""

from __future__ import annotations

from datetime import UTC, datetime
from importlib.metadata import version as pkg_version

import numpy as np
import pandas as pd
from baro.root_cause_analysis import robust_scorer

from rcagent_core.catalog import SERVICE_NAMES
from rcagent_core.features import FEATURES_VERSION
from rcagent_core.schemas import ColumnRank, RankedService, Ranking

# Smallest meaningful change per metric kind, in the matrix units (features.py): ms, MiB, fraction
# of the CPU limit, errors per minute, restarts per minute. Keys are matched by prefix of the
# metric part of the column name (`latency` covers latency-50/90/99 and latency-client-*).
SCALE_FLOORS: dict[str, float] = {
    "latency": 1.0,
    "mem": 1.0,
    "cpu": 0.005,
    "error": 1.0,
    "restarts": 1.0,
}


def scale_floor(column: str) -> float:
    metric = column.rsplit("_", 1)[-1]
    for prefix, floor in SCALE_FLOORS.items():
        if metric.startswith(prefix):
            return floor
    return 0.0


def _column_scores(matrix: pd.DataFrame, anomaly_index: int) -> list[tuple[str, float]]:
    """BARO's RobustScorer per column (median / IQR of the healthy part, max z of the anomalous part)
    with the scale floored at `scale_floor(column)`. IQR == 0 and no floor falls back to 1.0, as
    sklearn's RobustScaler does."""
    data = matrix.drop(columns=["time"], errors="ignore")
    normal = data.iloc[:anomaly_index]
    anomal = data.iloc[anomaly_index:]
    scores: list[tuple[str, float]] = []
    for col in data.columns:
        a = normal[col].to_numpy(dtype=float)
        b = anomal[col].to_numpy(dtype=float)
        if len(a) == 0 or len(b) == 0 or (np.all(a == a[0]) and np.all(b == a[0])):
            continue  # constant column → no evidence
        center = float(np.nanmedian(a))
        q25, q75 = np.nanpercentile(a, [25.0, 75.0])
        iqr = float(q75 - q25)
        scale = max(iqr, scale_floor(col))
        if scale == 0.0:
            scale = 1.0
        z = (b - center) / scale
        score = float(np.nanmax(z)) if len(z) else 0.0
        if not np.isfinite(score):
            score = 0.0
        scores.append((col, score))
    scores.sort(key=lambda x: x[1], reverse=True)
    return scores


class BaroLocalizer:
    method = "baro/scale-floor"  # BARO RobustScorer + per-metric scale floor (ADR-017)

    def __init__(self, service_names: tuple[str, ...] = SERVICE_NAMES) -> None:
        self.service_names = service_names
        try:
            self.version = pkg_version("fse-baro")
        except Exception:
            self.version = "unknown"

    def rank(self, matrix: pd.DataFrame, anomaly_index: int) -> Ranking:
        """Rank services given the feature matrix and the change-point row index."""
        anomaly_index = max(1, min(anomaly_index, len(matrix) - 1))
        baro_result = robust_scorer(matrix, anomalies=[anomaly_index])
        baro_columns: list[str] = list(baro_result["ranks"])
        scored = _column_scores(matrix, anomaly_index)
        ranked_columns = [c for c, _ in scored]
        scores = dict(scored)

        column_ranks = [ColumnRank(column=c, score=scores[c]) for c in ranked_columns]
        services: list[RankedService] = []
        seen: set[str] = set()
        for c in ranked_columns:
            service, metric = c.rsplit("_", 1)
            if service in seen or service not in self.service_names:
                continue
            seen.add(service)
            services.append(RankedService(service=service, score=scores.get(c, 0.0), best_metric=metric))
        for name in self.service_names:  # services without any varying column rank last
            if name not in seen:
                services.append(RankedService(service=name, score=0.0, best_metric=None))

        times = matrix["time"].tolist()
        return Ranking(
            method=self.method,
            version=self.version,
            features=FEATURES_VERSION,
            window_from=datetime.fromtimestamp(times[0], tz=UTC),
            window_to=datetime.fromtimestamp(times[-1], tz=UTC),
            anomaly_index=anomaly_index,
            ranks=services,
            column_ranks=column_ranks,
            column_ranks_baro=baro_columns,
        )
