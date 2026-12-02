"""Spend budget: inter-process safety, single clock read, exact caps, reservations."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from rcagent_core.llm import Budget, BudgetVerdict
from rcagent_core.llm.base import Caps

CAPS = Caps(incident_usd=0.25, daily_usd=10.0)
T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


WORKER = """
import sys
from pathlib import Path
from rcagent_core.llm import Budget
from rcagent_core.llm.base import Caps
budget = Budget(Path(sys.argv[1]), Caps(incident_usd=0.25, daily_usd=10.0))
for _ in range(int(sys.argv[3])):
    budget.charge(sys.argv[2], 0.001)
"""


def test_concurrent_charges_from_two_processes_lose_nothing(tmp_path: Path) -> None:
    procs = [subprocess.Popen([sys.executable, "-c", WORKER, str(tmp_path), f"i{i}", "40"]) for i in range(2)]
    for p in procs:
        assert p.wait(timeout=120) == 0
    budget = Budget(tmp_path, CAPS)
    assert budget.spent_today() == pytest.approx(0.08)
    assert budget.spent_incident("i0") == pytest.approx(0.04)
    day = json.loads(next(tmp_path.glob("2026-*.json")).read_text())
    assert len(day["charges"]) == 80
    assert day["total_micro_usd"] == 80_000
    assert not list(tmp_path.glob("*.tmp"))


def test_charge_reads_clock_once(tmp_path: Path) -> None:
    ticks = iter([datetime(2026, 10, 20, 23, 59, 59, tzinfo=UTC), datetime(2026, 10, 21, tzinfo=UTC)])
    budget = Budget(tmp_path, CAPS, lambda: next(ticks))
    budget.charge("i1", 0.1)  # a second clock read inside the call would raise StopIteration
    day = json.loads((tmp_path / "2026-10-20.json").read_text())
    assert day["charges"][0]["t"].startswith("2026-10-20T23:59:59")
    assert not (tmp_path / "2026-10-21.json").exists()


def test_exact_cap_is_allowed_despite_float_noise(tmp_path: Path) -> None:
    budget = Budget(tmp_path, Caps(incident_usd=0.3, daily_usd=10.0), lambda: T0)
    for _ in range(3):
        budget.charge("i1", 0.1)  # 0.1 + 0.1 + 0.1 != 0.3 in floats
    assert budget.spent_incident("i1") == pytest.approx(0.3)
    assert not budget.allow("i1", 0.000001)
    assert budget.allow("i2", 0.3)
    assert not budget.allow("i2", 0.300001)


def test_reserve_is_check_and_record(tmp_path: Path) -> None:
    budget = Budget(tmp_path, Caps(incident_usd=0.25, daily_usd=0.30), lambda: T0)
    assert budget.reserve("i1", 0.25)
    assert not budget.reserve("i1", 0.01)  # incident cap
    assert budget.reserve("i2", 0.05)  # daily cap reached exactly
    assert not budget.reserve("i3", 0.000001)
    assert budget.spent_today() == pytest.approx(0.30)
    budget.charge("i1", -0.05)  # settle: actual cost was lower than the estimate
    assert budget.spent_incident("i1") == pytest.approx(0.20)
    assert budget.reserve("i3", 0.05)


def test_refusal_names_the_cap_daily_first(tmp_path: Path) -> None:
    budget = Budget(tmp_path, Caps(incident_usd=0.25, daily_usd=0.30), lambda: T0)
    assert budget.reserve("i1", 0.25) == BudgetVerdict(ok=True)
    incident = budget.reserve("i1", 0.01)
    assert not incident and incident.cap == "incident"
    assert budget.reserve("i2", 0.05)  # the day is now at its cap
    daily = budget.reserve("i3", 0.01)
    assert not daily and daily.cap == "daily"
    both = budget.allow("i1", 0.01)  # over both caps: the daily cap (halts the matrix) is named
    assert not both and both.cap == "daily"
    assert budget.spent_today() == pytest.approx(0.30)  # refusals record nothing


def test_total_cap_counts_all_days_and_is_named_first(tmp_path: Path) -> None:
    caps = Caps(incident_usd=0.25, daily_usd=0.30, total_usd=0.40)
    day1 = Budget(tmp_path, caps, lambda: T0)
    assert day1.reserve("i1", 0.25)
    day2 = Budget(tmp_path, caps, lambda: T0 + timedelta(days=1))
    assert day2.spent_today() == 0.0 and day2.spent_total() == pytest.approx(0.25)
    assert day2.reserve("i2", 0.15)  # total cap reached exactly
    refused = day2.allow("i3", 0.000001)
    assert not refused and refused.cap == "total"
    day2.charge("i2", -0.05)  # a settled reservation frees total budget too
    assert day2.allow("i3", 0.05)
    assert not (tmp_path / f"{T0:%Y-%m-%d}.json").read_text().count("_earlier")


def test_default_caps_come_from_llms_yaml(tmp_path: Path) -> None:
    budget = Budget(tmp_path, clock=lambda: T0 + timedelta(hours=1))
    assert (budget.caps.incident_usd, budget.caps.daily_usd) == (0.25, 10.0)
