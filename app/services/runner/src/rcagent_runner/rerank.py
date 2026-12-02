"""Offline re-ranking of recorded incidents with the current feature set (ADR-016).

The ranking is a deterministic function of Prometheus data in the incident window, so a new
feature set can be evaluated on already-recorded incidents without re-injecting faults. Derived
records go to a separate experiment directory; raw records are never modified.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Protocol

import pandas as pd

from rcagent_core.detector import DetectorConfig
from rcagent_core.features import FEATURES_VERSION, index_at
from rcagent_core.localizer import BaroLocalizer
from rcagent_core.logging import get_logger
from rcagent_core.schemas import IncidentRecord
from rcagent_core.store import RunStore

log = get_logger(__name__)


class MatrixBuilder(Protocol):
    def build(self, start, end, step_s: int = 15) -> pd.DataFrame: ...  # type: ignore[no-untyped-def]


def rerank_record(
    record: IncidentRecord, builder: MatrixBuilder, localizer: BaroLocalizer, cfg: DetectorConfig
) -> IncidentRecord:
    """Return a copy of `record` whose ranking is recomputed on the current feature set."""
    derived = record.model_copy(deep=True)
    derived.notes = [
        *record.notes,
        f"rerank: ranking recomputed with {FEATURES_VERSION} from {record.run_id}",
    ]
    derived.config_snapshot = {
        **record.config_snapshot,
        "rerank_source_run_id": record.run_id,
        "features": FEATURES_VERSION,
    }
    det = record.detection
    if det is None or det.trigger == "timeout":
        derived.ranking = None
        return derived
    t_end = det.t_detect + timedelta(seconds=60)
    t_start = det.t_detect - timedelta(minutes=cfg.window_minutes)
    matrix = builder.build(t_start, t_end, cfg.step_seconds)
    split_at = det.t_change_estimate or det.t_detect
    derived.ranking = localizer.rank(matrix, index_at(matrix, split_at))
    return derived


def rerank_experiment(
    store: RunStore,
    source: str,
    target: str,
    *,
    builder: MatrixBuilder,
    localizer: BaroLocalizer,
    cfg: DetectorConfig,
) -> int:
    """Re-rank every record of `source` into experiment `target`; skips run ids already present."""
    done = store.run_ids(target)
    n = 0
    for record in store.iter_records(source):
        if record.run_id in done:
            continue
        derived = rerank_record(record, builder, localizer, cfg)
        derived.experiment_id = target
        store.write(derived)
        truth = record.ground_truth.target if record.ground_truth else None
        log.info(
            "rerank_done",
            run_id=record.run_id,
            old_rank=record.ranking.rank_of(truth) if record.ranking and truth else None,
            new_rank=derived.ranking.rank_of(truth) if derived.ranking and truth else None,
        )
        n += 1
    return n
