from datetime import UTC, datetime
from pathlib import Path

import pytest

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
    metrics_for,
)
from rcagent_core.store import RunStore

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


def make_record(ranks: list[str], truth: str = "cartservice") -> IncidentRecord:
    scenario = Scenario(id="cpu_stress-cartservice", fault_type="cpu_stress", target=truth)
    return IncidentRecord(
        run_id="20261020T120000Z-cpu_stress-cartservice-a-01",
        experiment_id="unit",
        configuration="a",
        seed=42,
        seq=1,
        scenario=scenario,
        versions=Versions(rcagent_core="0.1.0", baro="0.2.2"),
        load=Load(users=20, rate=2),
        ground_truth=GroundTruth(fault_type="cpu_stress", target=truth, t_inject=T0),
        detection=Detection(t_detect=T0, trigger="bocpd_and_slo", bocpd_index=30, latency_s=45.0),
        ranking=Ranking(
            version="0.2.2",
            window_from=T0,
            window_to=T0,
            anomaly_index=30,
            ranks=[RankedService(service=s, score=float(10 - i)) for i, s in enumerate(ranks)],
        ),
        outcome=Outcome(status="completed"),
    )


def test_metrics_truth_at_rank_two() -> None:
    m = metrics_for(make_record(["frontend", "cartservice", "redis-cart"]))
    assert (m.rank_of_truth, m.ac1, m.ac3, m.reciprocal_rank, m.detection_latency_s) == (2, 0, 1, 0.5, 45.0)


def test_metrics_truth_missing() -> None:
    m = metrics_for(make_record(["frontend", "redis-cart"]))
    assert (m.rank_of_truth, m.ac1, m.ac3, m.reciprocal_rank) == (None, 0, 0, 0.0)


def test_store_roundtrip_and_no_overwrite(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    record = make_record(["cartservice"])
    path = store.write(record)
    assert path == tmp_path / "raw" / "unit" / f"{record.run_id}.json"
    assert store.read(path) == record
    assert list(store.iter_records("unit")) == [record]
    assert store.run_ids("unit") == {record.run_id}
    with pytest.raises(FileExistsError):
        store.write(record)


def test_run_id_format() -> None:
    rid = RunStore.new_run_id(T0, "net_delay-checkoutservice", "full", 7)
    assert rid == "20261020T120000Z-net_delay-checkoutservice-full-07"
