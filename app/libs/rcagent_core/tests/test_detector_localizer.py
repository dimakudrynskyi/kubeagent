"""Detector and localizer on a synthetic incident (no cluster)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd

from rcagent_core.catalog import SERVICE_NAMES
from rcagent_core.detector import Detector, DetectorConfig, SloGate, SloState, Trigger, run_bocpd
from rcagent_core.features import METRICS, index_at
from rcagent_core.localizer import BaroLocalizer
from rcagent_core.schemas import Baseline

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
STEP = 15
ROWS = 61  # 15-minute window at 15 s
CP = 45


def synthetic_matrix(target: str = "cartservice", seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    times = [int(T0.timestamp()) + i * STEP for i in range(ROWS)]
    cols: dict[str, np.ndarray] = {}
    for svc in SERVICE_NAMES:
        for m in METRICS:
            base = {
                "cpu": 0.2,
                "mem": 50e6,
                "latency-50": 20,
                "latency-90": 60,
                "latency-99": 120,
                "error": 0.0,
            }[m]
            # healthy noise above the scale floors (ADR-017) so the comparison with BARO is exact
            noise = rng.normal(0, (0.05 if m == "cpu" else 0.02) * base if base else 0.0005, ROWS)
            cols[f"{svc}_{m}"] = base + noise
    # fault: cartservice CPU saturates, its latencies jump, frontend p99 degrades slightly
    cols[f"{target}_cpu"][CP:] += 0.75
    cols[f"{target}_latency-90"][CP:] += 400
    cols[f"{target}_latency-99"][CP:] += 900
    cols["frontend_latency-99"][CP:] += 300
    return pd.DataFrame({"time": times, **cols})


def test_bocpd_finds_change_point_after_injection_with_bounded_lag() -> None:
    cps = run_bocpd(synthetic_matrix())
    assert cps, "no change point found"
    assert all(cp < ROWS for cp in cps)
    # Online BOCPD reacts a few samples after the change (lag = detection latency); never before it.
    assert any(CP <= cp <= CP + 10 for cp in cps), cps


def test_localizer_ranks_target_first() -> None:
    ranking = BaroLocalizer().rank(synthetic_matrix(), CP)
    assert ranking.ranks[0].service == "cartservice"
    assert ranking.ranks[0].best_metric in {"cpu", "latency-90", "latency-99"}
    assert ranking.rank_of("frontend") is not None
    assert len(ranking.ranks) == len(SERVICE_NAMES)
    assert ranking.window_from == T0


def _slo_df(p99: float, err: float) -> pd.DataFrame:
    return pd.DataFrame(
        {"time": [0], "frontend_latency-99": [p99], "frontend_error": [err], "frontend_rps": [10.0]}
    )


def test_slo_gate_consecutive_and_reset() -> None:
    cfg = DetectorConfig()
    gate = SloGate(cfg.slo, Baseline(t_from=T0, t_to=T0, p99_ms={"frontend": 100.0}, error_rate={}, rps={}))
    s1 = gate.update(_slo_df(150.0, 0.0), T0)  # breach 1 (150 > 120)
    assert s1.breached_now and s1.consecutive == 1 and not gate.confirmed(s1)
    s2 = gate.update(_slo_df(110.0, 0.02), T0 + timedelta(seconds=15))  # breach 2 by error rate
    assert not gate.confirmed(s2) and s2.first_breach_at == T0
    s3 = gate.update(_slo_df(200.0, 0.0), T0 + timedelta(seconds=30))  # breach 3 → confirmed
    assert gate.confirmed(s3) and s3.consecutive == 3
    s4 = gate.update(_slo_df(100.0, 0.0), T0 + timedelta(seconds=45))  # healthy → reset
    assert s4.consecutive == 0 and s4.first_breach_at is None


def test_trigger_modes_and_slo_fallback() -> None:
    cfg = DetectorConfig()
    trig = Trigger(cfg)
    times = [int(T0.timestamp()) + i * STEP for i in range(ROWS)]
    now = datetime.fromtimestamp(times[-1], tz=UTC)
    fresh_breach = SloState(True, 3, 300.0, 0.0, now - timedelta(seconds=30))
    old_breach = SloState(True, 12, 300.0, 0.0, now - timedelta(seconds=200))
    healthy = SloState(False, 0, 100.0, 0.0, None)

    # recent change point (last row) + confirmed SLO → full trigger
    assert trig.decide(now, times, [ROWS - 1], fresh_breach, True) == ("bocpd_and_slo", ROWS - 1)
    # old change point (2 min ago) + confirmed SLO → not yet (breach too young for fallback)
    assert trig.decide(now, times, [ROWS - 9], fresh_breach, True) is None
    # SLO breach older than 180 s without a recent cp → slo_only fallback
    assert trig.decide(now, times, [], old_breach, True) == ("slo_only", None)
    # recent cp but healthy SLO → no trigger in default mode
    assert trig.decide(now, times, [ROWS - 1], healthy, False) is None
    # bocpd_only mode fires on the cp alone
    assert Trigger(DetectorConfig(trigger="bocpd_only")).decide(now, times, [ROWS - 1], healthy, False) == (
        "bocpd_only",
        ROWS - 1,
    )


def test_index_at_maps_time_to_split_row() -> None:
    df = synthetic_matrix()
    assert index_at(df, T0 + timedelta(seconds=STEP * CP)) == CP
    assert index_at(df, T0 - timedelta(hours=1)) == 1
    assert index_at(df, T0 + timedelta(hours=1)) == ROWS - 1


def test_evaluate_once_sets_change_estimate() -> None:
    """The scorer split must use the earliest evidence (BOCPD change point or first SLO breach)."""

    class Builder:
        def __init__(self) -> None:
            self.tick = 0

        def build(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
            return synthetic_matrix()

        def build_slo(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
            return _slo_df(300.0, 0.0)  # breached every tick

    cfg = DetectorConfig(trigger="slo_only")
    cfg.slo.consecutive = 2
    base = Baseline(t_from=T0, t_to=T0, p99_ms={"frontend": 100.0}, error_rate={}, rps={})
    det = Detector(Builder(), cfg, base, clock=lambda: T0, sleep=lambda s: None)  # type: ignore[arg-type]
    first, _ = det.evaluate_once(T0)
    assert first is None  # one breach is not enough
    second, _ = det.evaluate_once(T0 + timedelta(seconds=15))
    assert second is not None and second.trigger == "slo_only"
    assert second.t_change_estimate == T0 - timedelta(seconds=15)  # first breach at T0, minus one step


def test_error_only_fault_is_localised_despite_constant_healthy_errors() -> None:
    """BARO's preprocess would drop `frontend_error` (constant 0 before the fault); we keep it."""
    df = synthetic_matrix(target="cartservice")
    df["frontend_error"] = 0.0
    df.loc[CP:, "frontend_error"] = 230.0  # errors/min after a bad deploy
    # remove the cartservice fault so the error column is the only evidence
    for m in ("cpu", "latency-90", "latency-99"):
        df[f"cartservice_{m}"] = df[f"cartservice_{m}"].iloc[0]
    df["frontend_latency-99"] = df["frontend_latency-99"].iloc[0]
    ranking = BaroLocalizer().rank(df, CP)
    assert ranking.ranks[0].service == "frontend" and ranking.ranks[0].best_metric == "error"
    assert "frontend_error" not in ranking.column_ranks_baro  # BARO itself dropped the evidence


def test_ranking_matches_baro_when_no_constant_columns() -> None:
    # error columns are near-constant by construction (noise 5e-4 errors/min) and hit the floor
    df = synthetic_matrix().drop(columns=[c for c in synthetic_matrix().columns if c.endswith("_error")])
    ranking = BaroLocalizer().rank(df, CP)
    ours = [c.column for c in ranking.column_ranks]
    assert ours[:5] == ranking.column_ranks_baro[:5]


def test_scale_floor_stops_near_constant_columns_from_dominating() -> None:
    """ADR-017: an idle service's p99 with a 0.02 ms IQR must not outrank the real fault on a 40 ms blip."""
    df = synthetic_matrix(target="cartservice")
    df["currencyservice_latency-99"] = 4.95 + np.where(np.arange(ROWS) % 2 == 0, 0.0, 0.02)
    df.loc[CP + 2, "currencyservice_latency-99"] = 45.0  # one benign blip in the anomalous part
    ranking = BaroLocalizer().rank(df, CP)
    assert ranking.column_ranks_baro[0] == "currencyservice_latency-99"  # what BARO alone would say
    assert ranking.ranks[0].service == "cartservice"
    blip = next(c for c in ranking.column_ranks if c.column == "currencyservice_latency-99")
    assert 39 < blip.score < 41  # (45 - 4.95) / floor 1 ms, instead of ~2000 with the raw IQR
