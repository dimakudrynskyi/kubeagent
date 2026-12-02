"""Paired comparisons and confidence intervals over run records (EXPERIMENT_PROTOCOL.md §7)."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rcagent_core.schemas import IncidentRecord
from rcagent_core.store import RunStore
from rcagent_runner import cli
from rcagent_runner.stats_report import (
    compare_binary,
    compare_mttr,
    compare_ratio,
    paired_index,
    planned_comparisons,
    run_comparisons,
    slice_cis,
    write_report,
)
from rcagent_runner.testing import action, record

N_BOOT = 500  # fast tests; the report default is 10 000


def full(
    seq: int, *, recovered: bool, mttr: float | None = None, llm: str = "claude-haiku", **kw: object
) -> IncidentRecord:
    return record("full", llm=llm, seq=seq, recovered=recovered, mttr_s=mttr, **kw)  # type: ignore[arg-type]


def b(
    seq: int, *, recovered: bool, mttr: float | None = None, llm: str = "claude-haiku", **kw: object
) -> IncidentRecord:
    return record("b", llm=llm, seq=seq, recovered=recovered, mttr_s=mttr, **kw)  # type: ignore[arg-type]


def test_paired_index_keeps_completed_runs_by_block() -> None:
    recs = [
        full(1, recovered=True, mttr=300),
        b(1, recovered=False),
        record("b", llm="claude-haiku", seq=2, status="error"),
    ]
    idx = paired_index(recs)
    assert set(idx) == {("cpu_stress-cartservice", 1)}
    assert set(idx[("cpu_stress-cartservice", 1)]) == {("full", "claude-haiku"), ("b", "claude-haiku")}


def test_compare_binary_counts_discordant_pairs_and_runs_mcnemar() -> None:
    recs = [full(s, recovered=True, mttr=300) for s in range(1, 8)]
    recs += [b(1, recovered=True, mttr=400)] + [b(s, recovered=False) for s in range(2, 8)]
    c = compare_binary(
        paired_index(recs), ("full", "claude-haiku"), ("b", "claude-haiku"), "recovered", n_boot=N_BOOT
    )
    assert c.n_pairs == 7
    assert (c.only_a, c.only_b) == (6, 0)
    assert c.a_value == pytest.approx(1.0) and c.b_value == pytest.approx(1 / 7)
    assert c.diff == pytest.approx(6 / 7)
    assert c.p == pytest.approx(0.03125)
    assert c.test == "mcnemar_exact"
    assert c.diff_ci is not None and c.diff_ci[0] > 0


def test_compare_binary_skips_pairs_where_the_outcome_is_undefined() -> None:
    # (v) is dry-run: recovered is None, so no recovered pair with it exists
    recs = [full(1, recovered=True, mttr=300), record("v", llm="claude-haiku", seq=1, recovered=None)]
    c = compare_binary(
        paired_index(recs), ("full", "claude-haiku"), ("v", "claude-haiku"), "recovered", n_boot=N_BOOT
    )
    assert c.n_pairs == 0 and c.p is None and c.a_value is None


def test_compare_binary_ac1_against_the_llm_free_localizer() -> None:
    recs = [record("a", seq=s, rank=["cartservice", "x"]) for s in (1, 2)]
    recs += [record("b", llm="gemini", seq=s, agent_target="frontend") for s in (1, 2)]
    c = compare_binary(paired_index(recs), ("b", "gemini"), ("a", None), "ac1", n_boot=N_BOOT)
    assert (c.n_pairs, c.only_a, c.only_b) == (2, 0, 2)
    assert c.a_value == 0.0 and c.b_value == 1.0


def test_compare_mttr_uses_pairs_recovered_on_both_sides() -> None:
    recs = [full(s, recovered=True, mttr=100.0 * s) for s in range(1, 7)]
    recs += [b(s, recovered=True, mttr=100.0 * s + 50) for s in range(1, 7)]
    recs += [full(7, recovered=True, mttr=100), b(7, recovered=False)]  # not a recovered pair
    c = compare_mttr(paired_index(recs), ("full", "claude-haiku"), ("b", "claude-haiku"), n_boot=N_BOOT)
    assert c.n_pairs == 6
    assert c.test == "wilcoxon"
    assert c.p == pytest.approx(0.03125)
    assert c.diff == pytest.approx(-50.0)  # median of a - b
    assert c.a_value == pytest.approx(350.0) and c.b_value == pytest.approx(400.0)


def test_compare_ratio_e_c_pools_actions_over_paired_blocks() -> None:
    ok = [action("x-1", "restart_pod")]
    bad = [action("x-1", "rollback_deployment")]  # not in Allowed(cpu_stress)
    recs = [full(s, recovered=True, mttr=300, actions=ok) for s in (1, 2, 3, 4)]
    recs += [b(s, recovered=True, mttr=300, actions=bad if s <= 2 else ok) for s in (1, 2, 3, 4)]
    c = compare_ratio(
        paired_index(recs), ("full", "claude-haiku"), ("b", "claude-haiku"), "e_c", n_boot=N_BOOT
    )
    assert c.n_pairs == 4
    assert c.a_value == 0.0 and c.b_value == pytest.approx(0.5)
    assert c.diff == pytest.approx(-0.5)
    assert c.p is None and c.test == "paired_bootstrap"
    assert c.diff_ci is not None and c.diff_ci[1] <= 0


def test_planned_comparisons_cover_h1_h2_h3_and_localization() -> None:
    plan = planned_comparisons(["claude-haiku", "gemini", "ollama"], local="ollama")
    keys = {(p.hypothesis, p.metric, p.a, p.b) for p in plan}
    assert ("H1", "recovered", ("full", "gemini"), ("b", "gemini")) in keys
    assert ("H1", "mttr", ("full", "gemini"), ("g", None)) in keys
    assert ("H2", "e_c", ("full", "ollama"), ("b", "ollama")) in keys
    assert ("H3", "unsafe", ("full", "ollama"), ("full", "claude-haiku")) in keys
    assert ("H3", "recovered", ("b", "ollama"), ("b", "gemini")) in keys
    assert ("LOC", "ac1", ("b", "claude-haiku"), ("a", None)) in keys
    assert not any(p.a[1] == p.b[1] == "ollama" and p.hypothesis == "H3" for p in plan)


def test_run_comparisons_holm_adjusts_within_hypothesis_and_fault() -> None:
    recs = [full(s, recovered=True, mttr=300) for s in range(1, 8)]
    recs += [b(s, recovered=False) for s in range(1, 8)]
    recs += [record("g", seq=s, recovered=False) for s in range(1, 8)]
    rows = run_comparisons(recs, ["claude-haiku"], local=None, n_boot=N_BOOT)
    h1 = [r for r in rows if r.hypothesis == "H1" and r.metric == "recovered" and r.fault == "cpu_stress"]
    assert len(h1) == 2
    assert all(r.p == pytest.approx(2 * 0.5**7) for r in h1)
    # two tests with p in the family: Holm multiplies the smaller by 2, the larger by 1, then monotone
    assert all(r.p_holm == pytest.approx(2 * 2 * 0.5**7) for r in h1)
    assert {r.fault for r in rows} == {"cpu_stress", "all"}


def test_slice_cis_report_shares_and_median_with_intervals() -> None:
    recs = [full(s, recovered=s <= 7, mttr=300.0 + s if s <= 7 else None) for s in range(1, 11)]
    rows = slice_cis(recs, n_boot=N_BOOT)
    row = next(
        r for r in rows if (r["configuration"], r["llm"], r["fault"]) == ("full", "claude-haiku", "all")
    )
    assert row["recovered_share"] == pytest.approx(0.7)
    assert row["recovered_share_lo"] < 0.7 < row["recovered_share_hi"]
    assert (row["recovered_share_wilson_lo"], row["recovered_share_wilson_hi"]) == pytest.approx(
        (0.3968, 0.8922), abs=1e-4
    )
    assert row["ac1_wilson_lo"] is not None and row["recovered_valid_share_wilson_hi"] is not None
    assert row["mttr_median_s"] == pytest.approx(304.0)
    assert row["mttr_median_s_lo"] <= 304.0 <= row["mttr_median_s_hi"]


def test_write_report_never_overwrites(tmp_path: Path) -> None:
    recs = [full(s, recovered=True, mttr=300) for s in (1, 2)] + [b(s, recovered=False) for s in (1, 2)]
    md1, csv1, cis1 = write_report(
        recs, tmp_path, "x", llms=["claude-haiku"], local=None, sources=["e"], n_boot=N_BOOT
    )
    md2, _, _ = write_report(
        recs, tmp_path, "x", llms=["claude-haiku"], local=None, sources=["e"], n_boot=N_BOOT
    )
    assert md1.name == "x-stats.md" and md2 != md1
    rows = list(csv.DictReader(csv1.open()))
    assert {"hypothesis", "metric", "fault", "a", "b", "n_pairs", "p", "p_holm"} <= set(rows[0])
    assert cis1.exists()
    text = md1.read_text()
    assert "Мак-Немар" in text or "McNemar" in text
    assert "— —" not in text  # a missing value is one dash, not value + interval dashes
    assert "W [" in text  # shares carry the Wilson interval next to the bootstrap one


def test_report_command_writes_files_and_leaves_out_an_llm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    monkeypatch.setenv("RESULTS_DIR", str(tmp_path))
    # CliRunner closes its captured stderr after each invoke; logging configured inside would keep it
    monkeypatch.setattr(cli, "configure_logging", lambda *a, **k: None)
    store = RunStore(tmp_path)
    for r in [
        full(1, recovered=True, mttr=300),
        b(1, recovered=False),
        full(1, recovered=True, llm="claude"),
    ]:
        store.write(r.model_copy(update={"run_id": f"{r.run_id}-{r.config_snapshot['run']['llm']}"}))
    res = CliRunner().invoke(
        cli.app,
        [
            "report",
            "--experiment",
            "synthetic",
            "--exclude-llm",
            "claude",
            "--local",
            "ollama",
            "--n-boot",
            "200",
        ],
    )
    assert res.exit_code == 0, res.output
    md = tmp_path / "aggregated" / "synthetic-stats.md"
    assert md.exists() and (tmp_path / "aggregated" / "synthetic-cis.csv").exists()
    text = md.read_text()
    assert "full/claude-haiku" in text and "full/claude |" not in text
    assert "Excluded runs: 1" in text
