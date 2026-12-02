"""Aggregate localization metrics over run records (EXPERIMENT_PROTOCOL.md §5)."""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from rcagent_core.schemas import IncidentRecord, metrics_for


def _summary(all_records: list[IncidentRecord]) -> dict[str, Any]:
    # Runs that ended in an infrastructure error (telemetry outage, API disconnect) carry no
    # information about the localizer; they are counted but excluded from AC@k / MRR / latency.
    records = [r for r in all_records if r.outcome.status == "completed"]
    errors = len(all_records) - len(records)
    ms = [metrics_for(r) for r in records]
    n = len(ms)
    if n == 0:
        return {"n": 0, "errors": errors}
    detected = [r for r in records if r.detection and r.detection.trigger != "timeout"]
    latencies = [r.detection.latency_s for r in detected if r.detection and r.detection.latency_s is not None]
    out: dict[str, Any] = {
        "n": n,
        "errors": errors,
        "ac1": sum(m.ac1 for m in ms) / n,
        "ac3": sum(m.ac3 for m in ms) / n,
        "mrr": sum(m.reciprocal_rank for m in ms) / n,
        "detected_share": len(detected) / n,
    }
    if latencies:
        q = statistics.quantiles(latencies, n=4) if len(latencies) >= 2 else [latencies[0]] * 3
        out["detection_latency_s"] = {
            "median": statistics.median(latencies),
            "q1": q[0],
            "q3": q[2],
            "min": min(latencies),
            "max": max(latencies),
        }
    return out


def summarize(records: Iterable[IncidentRecord]) -> dict[str, Any]:
    """Overall and per-fault-type / per-configuration AC@1, AC@3, MRR, detection share and latency."""
    recs = list(records)
    by_fault: dict[str, list[IncidentRecord]] = defaultdict(list)
    by_conf: dict[str, list[IncidentRecord]] = defaultdict(list)
    for r in recs:
        by_fault[r.scenario.fault_type].append(r)
        by_conf[r.configuration].append(r)
    return {
        "overall": _summary(recs),
        "by_fault_type": {k: _summary(v) for k, v in sorted(by_fault.items())},
        "by_configuration": {k: _summary(v) for k, v in sorted(by_conf.items())},
    }


def rows(records: Iterable[IncidentRecord]) -> list[dict[str, Any]]:
    """One flat row per run for CSV export."""
    out: list[dict[str, Any]] = []
    for r in records:
        m = metrics_for(r)
        top3 = [x.service for x in (r.ranking.ranks[:3] if r.ranking else [])]
        out.append(
            {
                "run_id": r.run_id,
                "experiment_id": r.experiment_id,
                "configuration": r.configuration,
                "seq": r.seq,
                "fault_type": r.scenario.fault_type,
                "target": r.scenario.target,
                "t_inject": r.ground_truth.t_inject.isoformat() if r.ground_truth else "",
                "t_detect": r.detection.t_detect.isoformat() if r.detection else "",
                "trigger": r.detection.trigger if r.detection else "",
                "detection_latency_s": m.detection_latency_s,
                "rank_of_truth": m.rank_of_truth,
                "ac1": m.ac1,
                "ac3": m.ac3,
                "reciprocal_rank": round(m.reciprocal_rank, 4),
                "top3": "|".join(top3),
                "outcome": r.outcome.status,
            }
        )
    return out
