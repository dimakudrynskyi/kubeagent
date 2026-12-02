"""Scenario catalogue: configs/scenarios.yaml → Scenario objects; matrix expansion."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

import yaml

from rcagent_core.schemas import Configuration, Scenario

CHAOS_FAULTS = ("cpu_stress", "mem_stress", "net_delay")


def load_scenarios(path: Path) -> list[Scenario]:
    raw: dict[str, Any] = yaml.safe_load(path.read_text())
    targets: list[str] = list(raw["targets"])
    faults: dict[str, Any] = raw["faults"]
    out: list[Scenario] = []
    for fault_type in CHAOS_FAULTS:
        spec = {k: v for k, v in faults[fault_type].items() if k != "kind"}
        out.extend(
            Scenario(id=f"{fault_type}-{target}", fault_type=fault_type, target=target, params=dict(spec))  # type: ignore[arg-type]
            for target in targets
        )
    for target, spec in faults["bad_deploy"]["targets"].items():
        out.append(
            Scenario(id=f"bad_deploy-{target}", fault_type="bad_deploy", target=target, params=dict(spec))
        )
    return out


def by_id(scenarios: list[Scenario], scenario_id: str) -> Scenario:
    for s in scenarios:
        if s.id == scenario_id:
            return s
    raise KeyError(f"unknown scenario {scenario_id!r}; known: {[s.id for s in scenarios]}")


def expand_matrix(
    scenarios: list[Scenario], runs: int, configuration: Configuration, seed: int
) -> list[tuple[Scenario, Configuration, int]]:
    """All (scenario, configuration, seq) triples in a seeded shuffled order (protocol §4)."""
    plan = [(s, configuration, seq) for seq in range(1, runs + 1) for s in scenarios]
    random.Random(seed).shuffle(plan)  # noqa: S311  seeded, reproducible order; not security
    return plan
