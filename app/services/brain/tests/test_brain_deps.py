"""`build_deps` wires the SLO series builder with the detector's SLO rate window (I2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from rcagent_brain.deps import build_deps, slo_rate_window
from rcagent_brain.stages import StageStore
from rcagent_core.detector import DetectorConfig
from rcagent_core.settings import Settings

CONFIGS = Path(__file__).resolve().parents[3] / "configs"


def test_slo_window_comes_from_detector_yaml(tmp_path: Path) -> None:
    expected = DetectorConfig.load(CONFIGS / "detector.yaml").slo.rate_window
    assert slo_rate_window(CONFIGS) == expected == "2m"
    settings = Settings(CONFIGS_DIR=str(CONFIGS), RESULTS_DIR=str(tmp_path))  # type: ignore[call-arg]
    deps = build_deps({}, settings=settings, store=StageStore("sqlite:///:memory:"))
    assert getattr(deps.slo_source, "slo_window", None) == expected


def test_remediate_request_carries_an_optional_slo_window(kit: Any) -> None:
    assert kit.request().slo_window is None
    assert kit.request(slo_window="2m").slo_window == "2m"
    with pytest.raises(ValueError, match="slo_window"):
        kit.request(slo_window="two minutes")
