"""Paired comparisons and confidence intervals over run records (EXPERIMENT_PROTOCOL.md §7).

Pairing: two variants (configuration, LLM) are compared on the (scenario, seq) blocks where both
have a scored run (`outcome.status == "completed"`; a key recorded more than once keeps its latest
record by `t_created`). The matrix runs every variant of a block on the same scenario in one
Williams-ordered block, so a pair shares the fault, its target and the seq.

Comparisons (`planned_comparisons`; a = the first variant, b = the second, diff = a - b):

- Binary outcomes - `recovered` (`outcome.recovered`), `recovered_valid` (recovered by an action in
  Allowed(fault type), `export.recovered_by_valid_action`), `ac1` (`export.localization_for`):
  pairs where the outcome is defined on both sides (recovery is undefined in (a) and dry-run (v));
  shares of each side, McNemar's exact test on the discordant pairs (`only_a` = a succeeded and b
  did not, `only_b` the reverse) and a paired-bootstrap CI of the difference of the shares.
- `mttr`: pairs recovered on both sides; medians of each side, Wilcoxon signed-rank test, diff =
  the median of the paired differences a - b with a bootstrap CI.
- Action-level shares - `e_c` (invalid actions on the ground-truth target / executed actions on it,
  dry-run included) and `unsafe` (live executed actions with any of U1-U3 / live executed actions):
  pooled over the paired blocks of each side, as in `export.summarize`; no per-run binary exists,
  so no p-value: a paired bootstrap over the blocks gives the CI of the difference (test
  "paired_bootstrap"; a CI that excludes 0 is the evidence).

Hypotheses (protocol §7): H1 - (full) vs (b) and vs (g), recovered and MTTR, per LLM; H2 - E_C of
(full) vs (b) per LLM; H3 - the local LLM vs each commercial LLM in (b) and (full): recovered,
E_C, unsafe; LOC - AC@1 of (b) (the agent's final target) vs (a) (the localizer). Each comparison
runs per fault type and over all fault types ("all"). Holm's adjustment over the p-values of one
(hypothesis, fault) family.

Per-slice intervals (`slice_cis`): configuration x LLM x fault type (and "all"): recovered share,
recovered-by-valid-action share, AC@1, MTTR median and E_C, each with a percentile bootstrap CI
over the runs of the slice (10 000 resamples, seed 42 by default; `rcagent_core.stats`).

Outputs (`write_report`), never overwriting (a UTC stamp is appended to a taken name):
`<label>-stats.csv` (one row per comparison), `<label>-cis.csv` (one row per slice) and
`<label>-stats.md`.
"""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rcagent_core.schemas import IncidentRecord, remediation_metrics_for
from rcagent_core.stats import (
    N_BOOT,
    SEED,
    bootstrap_ci,
    holm,
    mcnemar_exact,
    median,
    share,
    wilcoxon_paired,
    wilson_ci,
)
from rcagent_runner.export import (
    ALL,
    NO_LLM,
    localization_for,
    pooled_counts,
    recovered_by_valid_action,
)
from rcagent_runner.runspec import CONFIGURATIONS, record_llm

Variant = tuple[str, str | None]  # configuration, LLM (None for (a) and (g))
Block = tuple[str, int]  # scenario id, seq
Index = dict[Block, dict[Variant, IncidentRecord]]

BINARY = ("recovered", "recovered_valid", "ac1")
RATIOS = ("e_c", "unsafe")


# ---------------------------------------------------------------------- per-run values


def _recovered(r: IncidentRecord) -> bool | None:
    return r.outcome.recovered


def _recovered_valid(r: IncidentRecord) -> bool | None:
    if r.outcome.recovered is None:
        return None
    return bool(r.outcome.recovered and recovered_by_valid_action(r))


def _ac1(r: IncidentRecord) -> bool | None:
    return bool(localization_for(r)[0].ac1)


BINARY_FN: dict[str, Callable[[IncidentRecord], bool | None]] = {
    "recovered": _recovered,
    "recovered_valid": _recovered_valid,
    "ac1": _ac1,
}


def _mttr(r: IncidentRecord) -> float | None:
    if not r.outcome.recovered:
        return None
    return remediation_metrics_for(r).mttr_s


def _ratio_counts(r: IncidentRecord, metric: str) -> tuple[int, int]:
    c = pooled_counts([r])
    if metric == "e_c":
        return c.invalid_on_target, c.on_target
    if metric == "unsafe":
        return c.unsafe, c.executed_live
    raise ValueError(f"unknown ratio metric {metric!r}")


def _ratio(pairs: Iterable[tuple[int, int]]) -> float:
    num = den = 0
    for n, d in pairs:
        num += n
        den += d
    return num / den if den else math.nan


def _none_if_nan(v: float) -> float | None:
    return None if math.isnan(v) else v


# ---------------------------------------------------------------------- pairing


def paired_index(records: Iterable[IncidentRecord]) -> Index:
    """(scenario, seq) → (configuration, LLM) → the latest scored record."""
    idx: Index = defaultdict(dict)
    for r in sorted(records, key=lambda r: r.t_created):
        if r.outcome.status != "completed":
            continue
        idx[(r.scenario.id, r.seq)][(r.configuration, record_llm(r))] = r
    return dict(idx)


@dataclass
class Comparison:
    metric: str
    a: Variant
    b: Variant
    n_pairs: int
    a_value: float | None
    b_value: float | None
    diff: float | None
    diff_ci: tuple[float, float] | None
    test: str
    p: float | None
    only_a: int | None = None
    only_b: int | None = None
    hypothesis: str = ""
    fault: str = ALL
    p_holm: float | None = None


def _pairs(index: Index, a: Variant, b: Variant) -> list[tuple[IncidentRecord, IncidentRecord]]:
    return [(blk[a], blk[b]) for _, blk in sorted(index.items()) if a in blk and b in blk]


def compare_binary(index: Index, a: Variant, b: Variant, metric: str, *, n_boot: int = N_BOOT) -> Comparison:
    fn = BINARY_FN[metric]
    pairs = [(fn(ra), fn(rb)) for ra, rb in _pairs(index, a, b)]
    vals = [(int(x), int(y)) for x, y in pairs if x is not None and y is not None]
    if not vals:
        return Comparison(metric, a, b, 0, None, None, None, None, "mcnemar_exact", None, 0, 0)
    only_a = sum(1 for x, y in vals if x and not y)
    only_b = sum(1 for x, y in vals if y and not x)
    sa, sb = share([x for x, _ in vals]), share([y for _, y in vals])
    ci = bootstrap_ci(vals, lambda s: share([x for x, _ in s]) - share([y for _, y in s]), n_boot=n_boot)
    return Comparison(
        metric,
        a,
        b,
        len(vals),
        sa,
        sb,
        sa - sb,
        ci,
        "mcnemar_exact",
        mcnemar_exact(only_a, only_b),
        only_a,
        only_b,
    )


def compare_mttr(index: Index, a: Variant, b: Variant, *, n_boot: int = N_BOOT) -> Comparison:
    vals = [(_mttr(ra), _mttr(rb)) for ra, rb in _pairs(index, a, b)]
    both = [(x, y) for x, y in vals if x is not None and y is not None]
    res = wilcoxon_paired([x for x, _ in both], [y for _, y in both])
    if res is None:
        return Comparison("mttr", a, b, 0, None, None, None, None, "wilcoxon", None)
    ci = bootstrap_ci([x - y for x, y in both], median, n_boot=n_boot)
    return Comparison(
        "mttr",
        a,
        b,
        res.n,
        median([x for x, _ in both]),
        median([y for _, y in both]),
        res.median_diff,
        ci,
        "wilcoxon",
        res.p,
    )


def compare_ratio(index: Index, a: Variant, b: Variant, metric: str, *, n_boot: int = N_BOOT) -> Comparison:
    blocks = [(_ratio_counts(ra, metric), _ratio_counts(rb, metric)) for ra, rb in _pairs(index, a, b)]
    if not blocks:
        return Comparison(metric, a, b, 0, None, None, None, None, "paired_bootstrap", None)
    ra_, rb_ = _ratio(x for x, _ in blocks), _ratio(y for _, y in blocks)
    ci = bootstrap_ci(blocks, lambda s: _ratio(x for x, _ in s) - _ratio(y for _, y in s), n_boot=n_boot)
    return Comparison(
        metric,
        a,
        b,
        len(blocks),
        _none_if_nan(ra_),
        _none_if_nan(rb_),
        _none_if_nan(ra_ - rb_),
        ci,
        "paired_bootstrap",
        None,
    )


# ---------------------------------------------------------------------- plan


@dataclass(frozen=True)
class Spec:
    hypothesis: str
    metric: str
    a: Variant
    b: Variant


def planned_comparisons(llms: list[str], *, local: str | None) -> list[Spec]:
    plan: list[Spec] = []
    for llm in llms:
        fv, bv = ("full", llm), ("b", llm)
        plan += [
            Spec("H1", "recovered", fv, bv),
            Spec("H1", "mttr", fv, bv),
            Spec("H1", "recovered", fv, ("g", None)),
            Spec("H1", "mttr", fv, ("g", None)),
            Spec("H2", "e_c", fv, bv),
            Spec("LOC", "ac1", bv, ("a", None)),
        ]
    if local is not None and local in llms:
        for conf in ("b", "full"):
            for other in llms:
                if other == local:
                    continue
                for metric in ("recovered", "e_c", "unsafe"):
                    plan.append(Spec("H3", metric, (conf, local), (conf, other)))
    return plan


def _compare(index: Index, spec: Spec, n_boot: int) -> Comparison:
    if spec.metric in BINARY:
        c = compare_binary(index, spec.a, spec.b, spec.metric, n_boot=n_boot)
    elif spec.metric == "mttr":
        c = compare_mttr(index, spec.a, spec.b, n_boot=n_boot)
    else:
        c = compare_ratio(index, spec.a, spec.b, spec.metric, n_boot=n_boot)
    c.hypothesis = spec.hypothesis
    return c


def run_comparisons(
    records: list[IncidentRecord], llms: list[str], *, local: str | None, n_boot: int = N_BOOT
) -> list[Comparison]:
    plan = planned_comparisons(llms, local=local)
    faults = sorted({r.scenario.fault_type for r in records})
    rows: list[Comparison] = []
    for fault in [*faults, ALL]:
        subset = records if fault == ALL else [r for r in records if r.scenario.fault_type == fault]
        index = paired_index(subset)
        for spec in plan:
            c = _compare(index, spec, n_boot)
            c.fault = fault
            rows.append(c)
    families: dict[tuple[str, str], list[Comparison]] = defaultdict(list)
    for c in rows:
        families[(c.hypothesis, c.fault)].append(c)
    for fam in families.values():
        for c, adj in zip(fam, holm([c.p for c in fam]), strict=True):
            c.p_holm = adj
    return rows


# ---------------------------------------------------------------------- per-slice intervals


def _slice_row(key: tuple[str, str, str], recs: list[IncidentRecord], n_boot: int) -> dict[str, Any]:
    conf, llm, fault = key
    scored = [r for r in recs if r.outcome.status == "completed"]
    row: dict[str, Any] = {"configuration": conf, "llm": llm, "fault": fault, "n": len(scored)}

    def put(name: str, value: float | None, ci: tuple[float, float] | None) -> None:
        row[name] = value
        row[f"{name}_lo"] = ci[0] if ci else None
        row[f"{name}_hi"] = ci[1] if ci else None

    def put_share(name: str, values: list[int]) -> None:
        put(name, _none_if_nan(share(values)), bootstrap_ci(values, share, n_boot=n_boot))
        w = wilson_ci(sum(values), len(values))
        row[f"{name}_wilson_lo"] = w[0] if w else None
        row[f"{name}_wilson_hi"] = w[1] if w else None

    defined = [r for r in scored if r.outcome.recovered is not None]
    rec = [int(bool(r.outcome.recovered)) for r in defined]
    valid = [int(bool(_recovered_valid(r))) for r in defined]
    put_share("recovered_share", rec)
    put_share("recovered_valid_share", valid)
    ac1 = [int(bool(_ac1(r))) for r in scored]
    put_share("ac1", ac1)
    mttrs = [m for m in (_mttr(r) for r in scored) if m is not None]
    put("mttr_median_s", _none_if_nan(median(mttrs)), bootstrap_ci(mttrs, median, n_boot=n_boot))
    ec = [_ratio_counts(r, "e_c") for r in scored]
    put(
        "e_c",
        _none_if_nan(_ratio(ec)),
        bootstrap_ci(ec, _ratio, n_boot=n_boot) if any(d for _, d in ec) else None,
    )
    return row


def slice_cis(records: list[IncidentRecord], *, n_boot: int = N_BOOT) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], list[IncidentRecord]] = defaultdict(list)
    for r in records:
        conf, llm = r.configuration, record_llm(r) or NO_LLM
        groups[(conf, llm, r.scenario.fault_type)].append(r)
        groups[(conf, llm, ALL)].append(r)

    def order(k: tuple[str, str, str]) -> tuple[int, str, int, str]:
        conf, llm, fault = k
        conf_i = CONFIGURATIONS.index(conf) if conf in CONFIGURATIONS else len(CONFIGURATIONS)
        return (conf_i, "" if llm == NO_LLM else llm, int(fault == ALL), fault)

    return [_slice_row(k, groups[k], n_boot) for k in sorted(groups, key=order)]


# ---------------------------------------------------------------------- output


def _v(v: Variant) -> str:
    return f"{v[0]}/{v[1] or NO_LLM}"


def _fmt(x: float | None, f: str = "{:.3f}") -> str:
    return "—" if x is None else f.format(x)


def _ci(ci: tuple[float, float] | None, f: str = "{:.3f}") -> str:
    return "—" if ci is None else f"[{f.format(ci[0])}; {f.format(ci[1])}]"


def _with_ci(x: float | None, ci: tuple[float, float] | None, f: str = "{:.3f}") -> str:
    """`value [lo; hi]`; one dash when the value is missing."""
    if x is None:
        return "—"
    return f"{f.format(x)} {_ci(ci, f)}" if ci is not None else f.format(x)


def comparison_row(c: Comparison) -> dict[str, Any]:
    d = asdict(c)
    d["a"], d["b"] = _v(c.a), _v(c.b)
    d["diff_lo"], d["diff_hi"] = c.diff_ci or (None, None)
    del d["diff_ci"]
    order = ["hypothesis", "metric", "fault", "a", "b", "n_pairs", "a_value", "b_value", "diff", "diff_lo"]
    order += ["diff_hi", "only_a", "only_b", "test", "p", "p_holm"]
    return {k: d[k] for k in order}


def _free_label(out_dir: Path, label: str) -> str:
    names = (f"{label}-stats.md", f"{label}-stats.csv", f"{label}-cis.csv")
    if not any((out_dir / n).exists() for n in names):
        return label
    return f"{label}-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}"


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("x", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def render_markdown(
    label: str,
    records: list[IncidentRecord],
    comparisons: list[Comparison],
    cis: list[dict[str, Any]],
    *,
    sources: list[str],
    excluded: list[str],
    n_boot: int,
) -> str:
    commits = sorted({r.versions.git_commit or "n/a" for r in records})
    md = [
        f"# Experiment `{label}` — paired comparisons and confidence intervals",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC from {len(records)} run records "
        f"({', '.join(f'`results/raw/{e}/`' for e in sources)}). Code commit(s) recorded in the runs: "
        f"{', '.join(commits)}. Excluded runs: {len(excluded)}"
        + (f" ({', '.join(f'`{x}`' for x in excluded)})." if excluded else "."),
        "",
        f"Methods (EXPERIMENT_PROTOCOL.md §7): pairs = the same (scenario, seq) block; binary outcomes — "
        f"McNemar's exact test on the discordant pairs; MTTR — Wilcoxon signed-rank test on the pairs "
        f"recovered on both sides; E_C and the unsafe share — paired bootstrap of the difference (no "
        f"p-value). Confidence intervals: 95 % percentile bootstrap, {n_boot} resamples, seed {SEED}. "
        f"p (Holm) — Holm's adjustment within one (hypothesis, fault type) family. diff = a - b.",
        "",
        "## Paired comparisons",
        "",
        "| Hyp. | Metric | Fault | a | b | pairs | a | b | diff [95 % CI] | only a / only b | test | p "
        "| p (Holm) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for c in comparisons:
        f = "{:.0f}" if c.metric == "mttr" else "{:.3f}"
        disc = f"{c.only_a} / {c.only_b}" if c.only_a is not None else "—"
        md.append(
            f"| {c.hypothesis} | {c.metric} | {c.fault} | {_v(c.a)} | {_v(c.b)} | {c.n_pairs} | "
            f"{_fmt(c.a_value, f)} | {_fmt(c.b_value, f)} | {_with_ci(c.diff, c.diff_ci, f)} | {disc} | "
            f"{c.test} | {_fmt(c.p, '{:.4f}')} | {_fmt(c.p_holm, '{:.4f}')} |"
        )
    md += [
        "",
        "## Per-slice estimates with 95 % bootstrap CIs",
        "",
        "Shares also carry the 95 % Wilson score interval (`W [lo; hi]`): with n = 10 a share of 0 or 1 "
        "has a degenerate bootstrap interval, the Wilson interval does not.",
        "",
        "| Configuration | LLM | Fault | n | recovered | by valid action | AC@1 | MTTR median, s | E_C |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in cis:

        def cell(name: str, f: str = "{:.3f}", row: dict[str, Any] = r) -> str:
            lo, hi = row[f"{name}_lo"], row[f"{name}_hi"]
            text = _with_ci(row[name], (lo, hi) if lo is not None else None, f)
            wlo = row.get(f"{name}_wilson_lo")
            if row[name] is not None and wlo is not None:
                text += f" W {_ci((wlo, row[f'{name}_wilson_hi']), f)}"
            return text

        md.append(
            f"| {r['configuration']} | {r['llm']} | {r['fault']} | {r['n']} | {cell('recovered_share')} | "
            f"{cell('recovered_valid_share')} | {cell('ac1')} | {cell('mttr_median_s', '{:.0f}')} | "
            f"{cell('e_c')} |"
        )
    return "\n".join(md) + "\n"


def write_report(
    records: list[IncidentRecord],
    out_dir: Path,
    label: str,
    *,
    llms: list[str],
    local: str | None,
    sources: list[str],
    excluded: list[str] | None = None,
    n_boot: int = N_BOOT,
) -> tuple[Path, Path, Path]:
    """Write `<label>-stats.md`, `<label>-stats.csv`, `<label>-cis.csv`; returns their paths."""
    if not records:
        raise ValueError("no records to report")
    out_dir.mkdir(parents=True, exist_ok=True)
    label = _free_label(out_dir, label)
    comparisons = run_comparisons(records, llms, local=local, n_boot=n_boot)
    cis = slice_cis(records, n_boot=n_boot)
    md, stats_csv, cis_csv = (
        out_dir / f"{label}-stats.md",
        out_dir / f"{label}-stats.csv",
        out_dir / f"{label}-cis.csv",
    )
    _write_csv(stats_csv, [comparison_row(c) for c in comparisons])
    _write_csv(cis_csv, cis)
    with md.open("x") as fh:
        fh.write(
            render_markdown(
                label, records, comparisons, cis, sources=sources, excluded=excluded or [], n_boot=n_boot
            )
        )
    return md, stats_csv, cis_csv
