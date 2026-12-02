from datetime import UTC, datetime

from rcagent_core.metrics import rows, summarize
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

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


def rec(fault: str, target: str, ranks: list[str], latency: float | None, seq: int) -> IncidentRecord:
    return IncidentRecord(
        run_id=f"r{seq}",
        experiment_id="e",
        configuration="a",
        seed=1,
        seq=seq,
        scenario=Scenario(id=f"{fault}-{target}", fault_type=fault, target=target),  # type: ignore[arg-type]
        versions=Versions(rcagent_core="0", baro="0"),
        load=Load(users=20, rate=2),
        ground_truth=GroundTruth(fault_type=fault, target=target, t_inject=T0),  # type: ignore[arg-type]
        detection=Detection(
            t_detect=T0, trigger="bocpd_and_slo" if latency is not None else "timeout", latency_s=latency
        ),
        ranking=Ranking(
            version="0",
            window_from=T0,
            window_to=T0,
            anomaly_index=1,
            ranks=[RankedService(service=s, score=1.0) for s in ranks],
        )
        if latency is not None
        else None,
        outcome=Outcome(status="completed"),
    )


def test_summarize_and_rows() -> None:
    records = [
        rec("cpu_stress", "cartservice", ["cartservice", "frontend"], 30.0, 1),
        rec("cpu_stress", "cartservice", ["frontend", "cartservice"], 60.0, 2),
        rec("net_delay", "frontend", ["frontend"], 45.0, 3),
        rec("net_delay", "frontend", [], None, 4),  # timeout → no ranking
    ]
    broken = rec("cpu_stress", "cartservice", [], None, 5)
    broken.outcome = Outcome(status="error", reason="RemoteDisconnected")
    records.append(broken)
    s = summarize(records)
    assert s["overall"]["n"] == 4 and s["overall"]["errors"] == 1  # the error run is counted, not scored
    assert s["overall"]["ac1"] == 0.5 and s["overall"]["ac3"] == 0.75
    assert abs(s["overall"]["mrr"] - (1 + 0.5 + 1 + 0) / 4) < 1e-9
    assert s["overall"]["detected_share"] == 0.75
    assert s["overall"]["detection_latency_s"]["median"] == 45.0
    assert s["by_fault_type"]["cpu_stress"]["ac1"] == 0.5
    assert s["by_fault_type"]["net_delay"]["n"] == 2

    r = rows(records)
    assert r[1]["rank_of_truth"] == 2 and r[1]["top3"] == "frontend|cartservice"
    assert r[3]["trigger"] == "timeout" and r[3]["rank_of_truth"] is None
