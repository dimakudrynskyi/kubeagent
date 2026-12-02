"""Statistics of EXPERIMENT_PROTOCOL.md §7: bootstrap CIs, exact McNemar, paired Wilcoxon, Holm."""

from __future__ import annotations

import math

import pytest

from rcagent_core.stats import (
    bootstrap_ci,
    holm,
    mcnemar_exact,
    median,
    share,
    wilcoxon_paired,
    wilson_ci,
)

# ---------------------------------------------------------------------- McNemar


def test_mcnemar_exact_matches_binomial_two_sided() -> None:
    # 6 discordant pairs all one way: 2 * 0.5**6 = 0.03125 (the smallest n with p < 0.05)
    assert mcnemar_exact(6, 0) == pytest.approx(0.03125)
    assert mcnemar_exact(0, 6) == pytest.approx(0.03125)
    # 5 vs 1: 2 * P(X <= 1 | n=6) = 2 * 7/64
    assert mcnemar_exact(5, 1) == pytest.approx(14 / 64)


def test_mcnemar_without_discordant_pairs_is_one() -> None:
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(3, 3) == 1.0  # capped at 1


# ---------------------------------------------------------------------- Wilcoxon


def test_wilcoxon_paired_reports_pairs_and_exact_p() -> None:
    a = [100.0, 200.0, 300.0, 400.0, 500.0, 600.0]
    b = [110.0, 220.0, 330.0, 440.0, 550.0, 660.0]  # every pair: b > a
    res = wilcoxon_paired(a, b)
    assert res is not None
    assert res.n == 6
    assert res.p == pytest.approx(0.03125)  # exact: all 6 signed ranks one way
    assert res.median_diff == pytest.approx(-35.0)  # median of a - b


def test_wilcoxon_paired_all_ties_is_one_and_empty_is_none() -> None:
    res = wilcoxon_paired([5.0, 6.0], [5.0, 6.0])
    assert res is not None and res.p == 1.0 and res.n == 2
    assert wilcoxon_paired([], []) is None


def test_wilcoxon_paired_rejects_unequal_lengths() -> None:
    with pytest.raises(ValueError, match="pairs"):
        wilcoxon_paired([1.0], [1.0, 2.0])


# ---------------------------------------------------------------------- bootstrap


def test_bootstrap_ci_is_seeded_and_brackets_the_estimate() -> None:
    values = [1, 0, 1, 1, 0, 1, 1, 1, 0, 1]  # 7 / 10
    ci = bootstrap_ci(values, share, n_boot=2000, seed=42)
    assert ci is not None and ci == bootstrap_ci(values, share, n_boot=2000, seed=42)
    lo, hi = ci
    assert lo < 0.7 < hi
    assert 0.3 <= lo and hi <= 1.0


def test_bootstrap_ci_of_a_constant_is_degenerate() -> None:
    assert bootstrap_ci([1, 1, 1], share, n_boot=500) == (1.0, 1.0)


def test_bootstrap_ci_skips_undefined_resamples() -> None:
    # a statistic undefined on some resamples (NaN) is ignored there, not propagated
    def first_ratio(blocks: list[tuple[int, int]]) -> float:
        num, den = sum(b[0] for b in blocks), sum(b[1] for b in blocks)
        return num / den if den else math.nan

    ci = bootstrap_ci([(1, 1), (0, 0), (0, 1)], first_ratio, n_boot=1000, seed=1)
    assert ci is not None and 0.0 <= ci[0] <= ci[1] <= 1.0


def test_bootstrap_ci_of_empty_input_is_none() -> None:
    assert bootstrap_ci([], share) is None


def test_median_and_share_helpers() -> None:
    assert median([3.0, 1.0, 2.0]) == 2.0
    assert share([1, 0, 1, 0]) == 0.5
    assert math.isnan(share([]))


# ---------------------------------------------------------------------- Holm


def test_holm_adjusts_step_down_and_keeps_order() -> None:
    adjusted = holm([0.01, 0.04, 0.03])
    # sorted: 0.01*3 = 0.03, 0.03*2 = 0.06, 0.04*1 -> max(0.04, 0.06) = 0.06
    assert adjusted == pytest.approx([0.03, 0.06, 0.06])


def test_holm_caps_at_one_and_passes_none_through() -> None:
    assert holm([0.6, None, 0.9]) == pytest.approx([1.0, None, 1.0])
    assert holm([]) == []


# ---------------------------------------------------------------------- Wilson


def test_wilson_ci_known_values() -> None:
    lo, hi = wilson_ci(10, 10)  # type: ignore[misc]
    assert (lo, hi) == pytest.approx((0.7225, 1.0), abs=1e-4)  # not degenerate, unlike the bootstrap
    assert wilson_ci(7, 10) == pytest.approx((0.3968, 0.8922), abs=1e-4)
    assert wilson_ci(0, 10) == pytest.approx((0.0, 0.2775), abs=1e-4)


def test_wilson_ci_of_no_trials_is_none() -> None:
    assert wilson_ci(0, 0) is None
