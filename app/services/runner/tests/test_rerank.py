from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from rcagent_core.catalog import SERVICE_NAMES
from rcagent_core.detector import DetectorConfig
from rcagent_core.localizer import BaroLocalizer
from rcagent_core.schemas import (
    Detection,
    GroundTruth,
    IncidentRecord,
    Load,
    Outcome,
    RankedService,
    Ranking,
    Scenario,
    Versions,
)
from rcagent_core.store import RunStore
from rcagent_runner.rerank import rerank_experiment

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


class SyntheticBuilder:
    """61-row matrix (15-min window) in which cartservice is the obvious culprit from row 45 on."""

    def build(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        rng = np.random.default_rng(1)
        rows, cp = 61, 45
        cols: dict[str, np.ndarray] = {}
        for svc in SERVICE_NAMES:
            for m, base in (
                ("cpu", 0.2),
                ("mem", 50.0),
                ("latency-50", 20.0),
                ("latency-99", 120.0),
                ("error", 0.0),
            ):
                cols[f"{svc}_{m}"] = base + rng.normal(0, 0.02 * base if base else 0.0005, rows)
        cols["cartservice_cpu"][cp:] += 0.75
        cols["cartservice_latency-99"][cp:] += 900
        return pd.DataFrame({"time": [int(start.timestamp()) + i * step_s for i in range(rows)], **cols})


def make_record(run_id: str, trigger: str = "bocpd_and_slo") -> IncidentRecord:
    sc = Scenario(id="cpu_stress-cartservice", fault_type="cpu_stress", target="cartservice")
    t_detect = T0 + timedelta(minutes=15) - timedelta(seconds=16 * 15)  # row 45 of a 61-row window
    return IncidentRecord(
        run_id=run_id,
        experiment_id="src",
        configuration="a",
        seed=1,
        seq=1,
        scenario=sc,
        versions=Versions(rcagent_core="0", baro="0"),
        load=Load(users=20, rate=2),
        ground_truth=GroundTruth(fault_type="cpu_stress", target="cartservice", t_inject=T0),
        detection=Detection(t_detect=t_detect, trigger=trigger, t_change_estimate=t_detect, latency_s=1.0),  # type: ignore[arg-type]
        ranking=Ranking(
            version="0",
            features="features-v1",
            window_from=T0,
            window_to=T0,
            anomaly_index=1,
            ranks=[
                RankedService(service="frontend", score=1.0),
                RankedService(service="cartservice", score=0.5),
            ],
        ),
        outcome=Outcome(status="completed"),
    )


def test_rerank_writes_derived_records_and_keeps_raw(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    store.write(make_record("r1"))
    store.write(make_record("r2", trigger="timeout"))
    n = rerank_experiment(
        store, "src", "src-rr", builder=SyntheticBuilder(), localizer=BaroLocalizer(), cfg=DetectorConfig()
    )
    assert n == 2
    derived = {r.run_id: r for r in store.iter_records("src-rr")}
    assert derived["r1"].ranking is not None and derived["r1"].ranking.ranks[0].service == "cartservice"
    assert derived["r1"].ranking.features == "features-v3"
    assert derived["r1"].config_snapshot["rerank_source_run_id"] == "r1"
    assert derived["r2"].ranking is None  # timeout stays a timeout
    raw = {r.run_id: r for r in store.iter_records("src")}
    assert raw["r1"].ranking is not None and raw["r1"].ranking.ranks[0].service == "frontend"  # untouched
    assert (
        rerank_experiment(
            store,
            "src",
            "src-rr",
            builder=SyntheticBuilder(),
            localizer=BaroLocalizer(),
            cfg=DetectorConfig(),
        )
        == 0
    )
