"""Incident detector: BARO's multivariate BOCPD on the sliding feature matrix, gated by the
user-facing SLO (ADR-012: trigger = BOCPD + SLO confirmation by default).

Pure decision logic (`SloGate`, `Trigger`) is separated from I/O (`Detector`) so it is unit-testable.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import yaml
from baro.anomaly_detection import bocpd
from pydantic import BaseModel, Field

from rcagent_core.features import FeatureMatrixBuilder
from rcagent_core.logging import get_logger
from rcagent_core.schemas import Baseline, Detection, TriggerKind

log = get_logger(__name__)


class SloConfig(BaseModel):
    service: str = "frontend"
    p99_factor: float = 1.2
    error_rate: float = 0.01
    consecutive: int = 3
    rate_window: str = "2m"


class DetectorConfig(BaseModel):
    window_minutes: int = 15
    step_seconds: int = 15
    poll_seconds: int = 15
    trigger: str = "bocpd_and_slo"
    recent_cp_seconds: int = 60
    slo: SloConfig = Field(default_factory=SloConfig)
    slo_only_after_seconds: int = 180
    t_max_detect_seconds: int = 300

    @classmethod
    def load(cls, path: Path) -> DetectorConfig:
        return cls.model_validate(yaml.safe_load(path.read_text()))


# ---------------------------------------------------------------------------- BOCPD


def run_bocpd(matrix: pd.DataFrame) -> list[int]:
    """Row indices of change points found by BARO's multivariate BOCPD (latency/error columns)."""
    data = matrix.drop(columns=["time"], errors="ignore")
    if data.shape[0] < 5:
        return []
    n = data.shape[0]
    # BARO's find_cps can report the position past the last row; keep only real rows.
    return [int(i) for i in bocpd(data) if 0 < int(i) < n]


# ---------------------------------------------------------------------------- SLO gate


@dataclass
class SloState:
    breached_now: bool
    consecutive: int
    p99_ms: float
    error_rate: float
    first_breach_at: datetime | None


class SloGate:
    def __init__(self, cfg: SloConfig, baseline: Baseline) -> None:
        self.cfg = cfg
        self.base_p99 = baseline.p99_ms.get(cfg.service, 0.0)
        self._consecutive = 0
        self._first_breach_at: datetime | None = None

    def is_breach(self, p99_ms: float, error_rate: float) -> bool:
        return p99_ms > self.cfg.p99_factor * self.base_p99 or error_rate >= self.cfg.error_rate

    def update(self, slo_df: pd.DataFrame, now: datetime) -> SloState:
        """Feed the latest SLO sample; track consecutive breaches."""
        row = slo_df.iloc[-1]
        p99 = float(row[f"{self.cfg.service}_latency-99"])
        err = float(row[f"{self.cfg.service}_error"])
        breached = self.is_breach(p99, err)
        if breached:
            self._consecutive += 1
            self._first_breach_at = self._first_breach_at or now
        else:
            self._consecutive = 0
            self._first_breach_at = None
        return SloState(breached, self._consecutive, p99, err, self._first_breach_at)

    def confirmed(self, state: SloState) -> bool:
        return state.consecutive >= self.cfg.consecutive


# ---------------------------------------------------------------------------- trigger policy


class Trigger:
    def __init__(self, cfg: DetectorConfig) -> None:
        self.cfg = cfg

    def decide(
        self,
        now: datetime,
        matrix_times: list[int],
        change_points: list[int],
        slo_state: SloState,
        slo_confirmed: bool,
    ) -> tuple[TriggerKind, int | None] | None:
        recent_cp = self._recent_change_point(now, matrix_times, change_points)
        mode = self.cfg.trigger
        if mode == "bocpd_only":
            return ("bocpd_only", recent_cp) if recent_cp is not None else None
        if mode == "slo_only":
            return ("slo_only", recent_cp) if slo_confirmed else None
        # bocpd_and_slo
        if recent_cp is not None and slo_confirmed:
            return ("bocpd_and_slo", recent_cp)
        if slo_confirmed and slo_state.first_breach_at is not None:
            breach_age = (now - slo_state.first_breach_at).total_seconds()
            if breach_age >= self.cfg.slo_only_after_seconds:
                return ("slo_only", recent_cp)
        return None

    def _recent_change_point(self, now: datetime, times: list[int], cps: list[int]) -> int | None:
        if not cps or not times:
            return None
        last = cps[-1]
        if last >= len(times):
            return None
        age = now.timestamp() - times[last]
        return last if age <= self.cfg.recent_cp_seconds else None


# ---------------------------------------------------------------------------- detector loop


class Detector:
    """Polls telemetry until the trigger fires or the deadline passes."""

    def __init__(
        self,
        builder: FeatureMatrixBuilder,
        cfg: DetectorConfig,
        baseline: Baseline,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.builder = builder
        self.builder.slo_window = cfg.slo.rate_window
        self.cfg = cfg
        self.gate = SloGate(cfg.slo, baseline)
        self.trigger = Trigger(cfg)
        self.clock = clock or (lambda: datetime.now(UTC))
        self.sleep = sleep
        self.last_matrix: pd.DataFrame | None = None
        # Earliest time the BOCPD history may include (the runner's clean-period start): the window
        # never reaches back into the previous incident. None = the full `window_minutes`.
        self.history_start: datetime | None = None

    def evaluate_once(self, now: datetime) -> tuple[Detection | None, dict[str, Any]]:
        start = now - timedelta(minutes=self.cfg.window_minutes)
        if self.history_start is not None and self.history_start > start:
            start = self.history_start
        matrix = self.builder.build(start, now, self.cfg.step_seconds)
        slo = self.builder.build_slo(
            now - timedelta(seconds=self.cfg.step_seconds * 3), now, self.cfg.step_seconds
        )
        self.last_matrix = matrix
        cps = run_bocpd(matrix)
        state = self.gate.update(slo, now)
        confirmed = self.gate.confirmed(state)
        decision = self.trigger.decide(now, matrix["time"].tolist(), cps, state, confirmed)
        info = {
            "cps": cps,
            "p99_ms": state.p99_ms,
            "error_rate": state.error_rate,
            "slo_consecutive": state.consecutive,
        }
        if decision is None:
            return None, info
        kind, cp_index = decision
        times = matrix["time"].tolist()
        candidates: list[datetime] = []
        if cp_index is not None and cp_index < len(times):
            candidates.append(datetime.fromtimestamp(times[cp_index], tz=UTC))
        if state.first_breach_at is not None:
            # the breach became visible at this sample; the SLO rate window lags, so step back by it
            candidates.append(state.first_breach_at - timedelta(seconds=self.cfg.step_seconds))
        detection = Detection(
            t_detect=now,
            trigger=kind,
            bocpd_index=cp_index,
            t_change_estimate=min(candidates) if candidates else None,
            slo_breach_samples=state.consecutive,
        )
        return detection, info

    def wait_for_incident(self, t_start: datetime, deadline: datetime) -> Detection:
        """Block until a Detection or until `deadline` (returns a `timeout` Detection then)."""
        while True:
            now = self.clock()
            detection, info = self.evaluate_once(now)
            log.info("detector_tick", t=now.isoformat(), **info)
            if detection is not None:
                detection.latency_s = (detection.t_detect - t_start).total_seconds()
                return detection
            if now >= deadline:
                return Detection(t_detect=now, trigger="timeout", latency_s=(now - t_start).total_seconds())
            self.sleep(self.cfg.poll_seconds)
