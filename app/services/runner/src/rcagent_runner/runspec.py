"""What one run is (configuration x LLM x mode), its validation, its run id and the matrix plan.

Configurations (EXPERIMENT_PROTOCOL.md §3, ARCHITECTURE.md §5): (a) localizer only and (g) localizer +
rules are LLM-independent: `llm` is None and the mode is auto. (v) records a recommendation: mode is
always dry-run. (b) and (full) need an LLM; their mode is auto, dry-run or human-approve (the last one
only through the brain HTTP service). The same rules as the control plane's `InjectSerializer`.
"""

from __future__ import annotations

import random
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import get_args

from rcagent_core.schemas import ActionMode, Configuration, IncidentRecord, Scenario
from rcagent_core.store import RunStore

CONFIGURATIONS: tuple[str, ...] = get_args(Configuration)
MODES: tuple[str, ...] = get_args(ActionMode)
LLM_FREE: tuple[str, ...] = ("a", "g")  # configurations that use no LLM (one run per seq, llm=None)


def effective_mode(configuration: str, mode: str) -> ActionMode | None:
    """The mode a run actually uses: None for (a) (no remediation), auto for (g), dry-run for (v)."""
    if configuration == "a":
        return None
    if configuration == "g":
        return "auto"
    if configuration == "v":
        return "dry-run"
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    return mode  # type: ignore[return-value]


def validate_run(configuration: str, llm: str | None, mode: str, known_llms: Iterable[str]) -> dict[str, str]:
    """Field → error message (empty = valid)."""
    errors: dict[str, str] = {}
    if configuration not in CONFIGURATIONS:
        return {"configuration": f"unknown configuration; known: {list(CONFIGURATIONS)}"}
    if mode not in MODES:
        errors["mode"] = f"unknown mode; known: {list(MODES)}"
    if configuration in LLM_FREE:
        if llm is not None:
            errors["llm"] = f"configuration ({configuration}) uses no LLM; llm must be null"
        if mode != "auto":
            errors["mode"] = f"configuration ({configuration}) runs without the agent; mode must be auto"
        return errors
    known = set(known_llms)
    if llm is None:
        errors["llm"] = f"required for configuration ({configuration})"
    elif llm not in known:
        errors["llm"] = f"unknown LLM configuration; known: {sorted(known)}"
    if configuration == "v" and mode != "dry-run":
        errors["mode"] = "configuration (v) recommends without executing; mode must be dry-run"
    return errors


def new_run_id(
    now: datetime, scenario_id: str, configuration: Configuration, llm: str | None, seq: int
) -> str:
    """`<UTC stamp>-<scenario>-<configuration>[-<llm>]-<seq>`; without an LLM identical to Stage 2."""
    if llm is None:
        return RunStore.new_run_id(now, scenario_id, configuration, seq)
    return f"{now:%Y%m%dT%H%M%SZ}-{scenario_id}-{configuration}-{llm}-{seq:02d}"


@dataclass(frozen=True)
class PlanItem:
    scenario: Scenario
    configuration: Configuration
    llm: str | None
    seq: int
    block_position: int = 0  # 0-based position inside its (scenario, seq) block

    @property
    def key(self) -> tuple[str, str, str | None, int]:
        return (self.scenario.id, self.configuration, self.llm, self.seq)


def variants(configurations: Iterable[str], llms: Iterable[str]) -> list[tuple[Configuration, str | None]]:
    """(configuration, llm) pairs: LLM-free configurations once with llm=None, the others per LLM."""
    llm_list = list(llms)
    out: list[tuple[Configuration, str | None]] = []
    for conf in configurations:
        if conf not in CONFIGURATIONS:
            raise ValueError(f"unknown configuration {conf!r}")
        if conf in LLM_FREE:
            out.append((conf, None))  # type: ignore[arg-type]
        else:
            out.extend((conf, llm) for llm in llm_list)  # type: ignore[misc]
    return out


def williams_rows(n: int) -> list[list[int]]:
    """Williams design (balanced Latin square) on n treatments: every treatment appears once in every
    position and, over all rows, every treatment immediately precedes every other one equally often
    (first-order carry-over balanced). n rows for even n, 2n (rows and their reverses) for odd n."""
    if n <= 0:
        return []
    first = [0]
    lo, hi = 1, n - 1
    for i in range(1, n):
        if i % 2:
            first.append(lo)
            lo += 1
        else:
            first.append(hi)
            hi -= 1
    rows = [[(x + r) % n for x in first] for r in range(n)]
    if n % 2:
        rows += [list(reversed(row)) for row in rows]
    return rows


def runs_per_scenario(scenarios: list[Scenario], runs_per_fault: int, seed: int) -> dict[str, int]:
    """Spread `runs_per_fault` runs of each fault type over its targets (protocol §4: 10 over 3
    targets = 4/3/3); which targets get the extra runs is seeded."""
    rng = random.Random(f"{seed}-runs-per-fault")  # noqa: S311  seeded, reproducible; not security
    by_fault: dict[str, list[Scenario]] = {}
    for sc in scenarios:
        by_fault.setdefault(sc.fault_type, []).append(sc)
    out: dict[str, int] = {}
    for fault in sorted(by_fault):
        group = sorted(by_fault[fault], key=lambda s: s.id)
        base, rem = divmod(runs_per_fault, len(group))
        extra = set(rng.sample([s.id for s in group], rem))
        for sc in group:
            out[sc.id] = base + (1 if sc.id in extra else 0)
    return out


def expand_plan(
    scenarios: list[Scenario],
    configurations: Iterable[str],
    llms: Iterable[str],
    runs: int,
    seed: int,
    *,
    runs_per_fault: int | None = None,
) -> list[PlanItem]:
    """The matrix in a seeded order (protocol §4).

    Seqs: 1..`runs` for every scenario, or (`runs_per_fault`) the fault type's runs spread over its
    targets (`runs_per_scenario`). Order: for each seq the scenarios that have it, in a seeded random
    order; each (scenario, seq) is a block holding all (configuration, llm) variants back to back, so
    configurations alternate incident by incident and every variant of a pair runs under nearly the
    same stand state (the McNemar pairs, protocol §7). The variant order inside a block follows a
    Williams design (`williams_rows`): the variants are mapped to treatments by a seeded shuffle, each
    scenario starts on a seeded row and moves one row per seq, so positions and carry-over are
    balanced instead of left to a free shuffle."""
    rng = random.Random(seed)  # noqa: S311  seeded, reproducible order; not security
    pairs = variants(configurations, llms)
    rng.shuffle(pairs)
    rows = williams_rows(len(pairs))
    counts = (
        runs_per_scenario(scenarios, runs_per_fault, seed)
        if runs_per_fault is not None
        else {s.id: runs for s in scenarios}
    )
    offsets = {s.id: rng.randrange(len(rows)) if rows else 0 for s in scenarios}
    plan: list[PlanItem] = []
    for seq in range(1, max(counts.values(), default=0) + 1):
        order = [s for s in scenarios if counts.get(s.id, 0) >= seq]
        rng.shuffle(order)
        for sc in order:
            row = rows[(offsets[sc.id] + seq - 1) % len(rows)]
            plan.extend(
                PlanItem(sc, pairs[t][0], pairs[t][1], seq, block_position=pos) for pos, t in enumerate(row)
            )
    return plan


def record_llm(record: IncidentRecord) -> str | None:
    """The LLM configuration name of a record (`config_snapshot["run"]["llm"]`, else the brain's
    `config_snapshot["llm"]["name"]`); None for (a), (g) and Stage 2 records."""
    run = record.config_snapshot.get("run")
    if isinstance(run, dict) and "llm" in run:
        value = run["llm"]
        return str(value) if value is not None else None
    llm = record.config_snapshot.get("llm")
    if isinstance(llm, dict) and llm.get("name"):
        return str(llm["name"])
    return None


def record_key(record: IncidentRecord) -> tuple[str, str, str | None, int]:
    """(scenario, configuration, llm, seq) of a record — the matrix resume key."""
    return (record.scenario.id, record.configuration, record_llm(record), record.seq)
