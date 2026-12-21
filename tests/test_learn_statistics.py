"""src/learn/statistics.py — known-answer tests against scipy / hand values."""

from __future__ import annotations

import math

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from scipy import stats as sps

from src.learn.statistics import (
    EULER_MASCHERONI,
    DeflatedSharpeResult,
    HypothesisVerdict,
    SharpeStats,
    benjamini_hochberg,
    bonferroni_threshold,
    deflated_sharpe_ratio,
    expected_max_sharpe,
    judge_hypothesis,
    sharpe_stats,
    trial_variance_from_sharpes,
)


def _returns(n: int, mean: float, sd: float, seed: int = 0) -> np.ndarray:
    return np.random.default_rng(seed).normal(mean, sd, n)


# --- sharpe_stats -----------------------------------------------------------


def test_sharpe_stats_matches_numpy_and_scipy():
    r = _returns(500, 0.001, 0.01, seed=1)
    s = sharpe_stats(r)
    assert s.sharpe == pytest.approx(r.mean() / r.std(ddof=1))
    assert s.skewness == pytest.approx(sps.skew(r))
    assert s.kurtosis == pytest.approx(sps.kurtosis(r, fisher=False))
    assert s.n_observations == 500
    # normal data -> kurtosis near 3 (non-excess scale)
    assert 2.5 < s.kurtosis < 3.6


def test_sharpe_stats_annualized():
    s = SharpeStats(0.1, 100, 0.0, 3.0, periods_per_year=252)
    assert s.annualized == pytest.approx(0.1 * math.sqrt(252))


def test_sharpe_stats_drops_non_finite():
    s = sharpe_stats([0.01, float("nan"), -0.01, float("inf"), 0.02])
    assert s.n_observations == 3


@pytest.mark.parametrize("data", [[], [0.01], [0.02, 0.02, 0.02], [float("nan")] * 5])
def test_sharpe_stats_degenerate_inputs_are_zero(data):
    s = sharpe_stats(data)
    assert s.sharpe == 0.0
    assert s.kurtosis == 3.0
    assert s.skewness == 0.0


def test_standard_error_hand_value_normal():
    # skew=0, kurt=3: var = (1 + 0.5*SR^2)/(n-1)
    s = SharpeStats(0.2, 101, 0.0, 3.0)
    assert s.standard_error == pytest.approx(math.sqrt((1 + 0.5 * 0.04) / 100))


def test_standard_error_lo_skew_kurtosis_terms():
    s = SharpeStats(0.3, 51, -1.0, 5.0)
    expected = math.sqrt((1 + 1.0 * 0.3 + (4 / 4) * 0.09) / 50)
    assert s.standard_error == pytest.approx(expected)


def test_standard_error_small_n_is_inf():
    assert SharpeStats(0.1, 1, 0.0, 3.0).standard_error == float("inf")


def test_standard_error_negative_variance_is_floored():
    # large positive skew * SR can drive the bracket negative; must not raise.
    s = SharpeStats(5.0, 10, 3.0, 1.0)
    assert s.standard_error == pytest.approx(math.sqrt(1e-12))


# --- expected_max_sharpe ----------------------------------------------------


def test_expected_max_sharpe_matches_formula_via_scipy():
    n, var = 150, 0.0004
    expected = math.sqrt(var) * (
        (1 - EULER_MASCHERONI) * sps.norm.ppf(1 - 1 / n)
        + EULER_MASCHERONI * sps.norm.ppf(1 - 1 / (n * math.e))
    )
    assert expected_max_sharpe(n, var) == pytest.approx(expected)
    # published sanity: for N=100 and unit variance the bound is ~2.5
    assert 2.4 < expected_max_sharpe(100, 1.0) < 2.7


@pytest.mark.parametrize("n", [0, 1, -3])
def test_expected_max_sharpe_no_multiplicity(n):
    assert expected_max_sharpe(n, 1.0) == 0.0


def test_expected_max_sharpe_monotone_in_trials_and_variance():
    vals = [expected_max_sharpe(n, 0.01) for n in (2, 10, 100, 1000, 10000)]
    assert vals == sorted(vals)
    assert expected_max_sharpe(100, 0.04) == pytest.approx(2 * expected_max_sharpe(100, 0.01))


def test_expected_max_sharpe_zero_variance_does_not_blow_up():
    assert expected_max_sharpe(100, 0.0) == pytest.approx(1e-6 * expected_max_sharpe(100, 1.0))


# --- trial variance ---------------------------------------------------------


def test_trial_variance_matches_numpy_and_ignores_nonfinite():
    sh = [0.1, 0.2, 0.05, float("nan"), 0.3, float("inf")]
    assert trial_variance_from_sharpes(sh) == pytest.approx(np.var([0.1, 0.2, 0.05, 0.3], ddof=1))


def test_trial_variance_too_few():
    assert trial_variance_from_sharpes([]) == 0.0
    assert trial_variance_from_sharpes([0.4]) == 0.0
    assert trial_variance_from_sharpes([float("nan"), 0.4]) == 0.0


# --- deflated sharpe --------------------------------------------------------


def test_dsr_matches_manual_normal_cdf():
    r = _returns(400, 0.002, 0.01, seed=3)
    res = deflated_sharpe_ratio(r, n_trials=50, variance_of_trials=0.0004)
    st_ = sharpe_stats(r)
    bench = expected_max_sharpe(50, 0.0004)
    z = (st_.sharpe - bench) / st_.standard_error
    assert res.deflated_probability == pytest.approx(sps.norm.cdf(z), abs=1e-6)
    assert res.benchmark_sharpe == pytest.approx(bench, abs=1e-6)
    assert res.n_trials == 50 and res.n_observations == 400


def test_dsr_single_trial_zero_benchmark_is_psr_at_zero():
    r = _returns(400, 0.002, 0.01, seed=3)
    res = deflated_sharpe_ratio(r, n_trials=1, variance_of_trials=0.5)
    assert res.benchmark_sharpe == 0.0


def test_dsr_more_trials_lowers_probability():
    r = _returns(400, 0.0015, 0.01, seed=4)
    probs = [deflated_sharpe_ratio(r, n, 0.0004).deflated_probability for n in (1, 10, 100, 1000)]
    assert probs == sorted(probs, reverse=True)
    assert probs[0] > probs[-1]


def test_dsr_pure_noise_is_not_significant():
    r = _returns(500, 0.0, 0.01, seed=5)
    assert not deflated_sharpe_ratio(r, 100, 0.0004).is_significant


def test_dsr_strong_edge_is_significant():
    r = _returns(1000, 0.004, 0.01, seed=6)
    res = deflated_sharpe_ratio(r, 100, 0.0004)
    assert res.is_significant
    assert "HAYATTA KALDI" in res.verdict()


def test_dsr_too_few_observations_is_rejected():
    res = deflated_sharpe_ratio([0.01], 10, 0.01)
    assert res.deflated_probability == 0.0
    assert not res.is_significant
    assert "REDDEDILDI" in res.verdict()


def test_dsr_threshold_boundary_is_inclusive():
    mk = lambda p: DeflatedSharpeResult(0.1, 0.05, p, 10, 100, 0.0, 3.0, threshold=0.95)  # noqa: E731
    assert mk(0.95).is_significant
    assert not mk(0.9499).is_significant


# --- multiple testing -------------------------------------------------------


def test_bonferroni():
    assert bonferroni_threshold(0.05, 10) == pytest.approx(0.005)
    assert bonferroni_threshold(0.05, 0) == 0.05  # guarded against div by zero


def test_bh_known_example():
    # Classic worked example: alpha=0.05, m=10 -> thresholds k*0.005
    p = [0.001, 0.008, 0.039, 0.041, 0.042, 0.06, 0.074, 0.205, 0.212, 0.216]
    # k=2: 0.008 <= 0.010 passes; k=3: 0.039 > 0.015; so first two only
    assert benjamini_hochberg(p) == [True, True] + [False] * 8


def test_bh_step_up_accepts_everything_below_largest_passing_rank():
    # 0.03 fails its own threshold (rank 2: 0.025) but 0.04 at rank 3 (<=0.0375? no)
    p = [0.01, 0.03, 0.036]  # thresholds .0167 .0333 .05 -> rank3 passes -> all accepted
    assert benjamini_hochberg(p) == [True, True, True]


def test_bh_preserves_input_order():
    p = [0.9, 0.001, 0.5, 0.002]
    assert benjamini_hochberg(p) == [False, True, False, True]


def test_bh_edges():
    assert benjamini_hochberg([]) == []
    assert benjamini_hochberg([0.5, 0.6]) == [False, False]
    assert benjamini_hochberg([0.05], alpha=0.05) == [True]  # boundary inclusive


@settings(deadline=None, max_examples=100)
@given(st.lists(st.floats(0, 1, allow_nan=False), min_size=1, max_size=40))
def test_bh_matches_reference_implementation(p):
    m = len(p)
    order = sorted(range(m), key=lambda i: p[i])
    k_max = 0
    for rank, i in enumerate(order, start=1):
        if p[i] <= 0.05 * rank / m:
            k_max = rank
    expected = [False] * m
    for rank, i in enumerate(order, start=1):
        if rank <= k_max:
            expected[i] = True
    assert benjamini_hochberg(p) == expected


@settings(deadline=None, max_examples=50)
@given(st.lists(st.floats(0, 1, allow_nan=False), min_size=1, max_size=30))
def test_bh_never_rejects_more_strict_than_bonferroni(p):
    bh = benjamini_hochberg(p)
    bonf = [x <= bonferroni_threshold(0.05, len(p)) for x in p]
    assert all(b for b, bo in zip(bh, bonf, strict=True) if bo)


# --- judge_hypothesis -------------------------------------------------------


def _edge(n=400, mean=0.004, sd=0.01, seed=6):
    return list(_returns(n, mean, sd, seed))


def test_judge_passes_real_edge():
    v = judge_hypothesis("h", _edge(), 1.8, n_trials=100, variance_of_trials=0.0004)
    assert v.passed and v.rejection_reason is None and v.deflated is not None


def test_judge_sample_boundary():
    r = _edge(n=200)
    assert judge_hypothesis("h", r, 1.8, 100, 0.0004).passed
    v = judge_hypothesis("h", r[:199], 1.8, 100, 0.0004)
    assert not v.passed and "ornek 199" in v.rejection_reason
    assert v.deflated is None


def test_judge_profit_factor_boundary_is_strict():
    r = _edge()
    v = judge_hypothesis("h", r, 1.3, 100, 0.0004)  # exactly at threshold -> rejected
    assert not v.passed and "profit factor" in v.rejection_reason
    assert judge_hypothesis("h", r, 1.3001, 100, 0.0004).passed


def test_judge_sample_checked_before_pf():
    v = judge_hypothesis("h", _edge(n=10), 0.5, 100, 0.0004)
    assert "ornek" in v.rejection_reason


def test_judge_multiple_testing_kills_marginal_edge():
    r = list(_returns(250, 0.0012, 0.01, seed=7))
    lone = judge_hypothesis("h", r, 1.5, n_trials=1, variance_of_trials=0.0004)
    many = judge_hypothesis("h", r, 1.5, n_trials=5000, variance_of_trials=0.0004)
    assert lone.deflated.deflated_probability > many.deflated.deflated_probability
    assert not many.passed and "coklu test" in many.rejection_reason


def test_judge_custom_thresholds_respected():
    r = _edge(n=50)
    assert judge_hypothesis("h", r, 1.8, 100, 0.0004, min_sample=50).passed
    v = judge_hypothesis("h", r, 1.8, 100, 0.0004, min_sample=50, min_profit_factor=2.0)
    assert not v.passed


def test_rejection_record_format():
    v = judge_hypothesis("h", _edge(n=5), 1.0, 10, 0.01)
    rec = v.as_rejection_record("2026-01-01")
    assert rec["isim"] == "h" and rec["deflated_sharpe"] is None
    assert rec["ornek_sayisi"] == 5 and rec["test_tarihi"] == "2026-01-01"
    assert rec["tekrar_test_edilebilir_kosul"]
    ok = judge_hypothesis("h", list(_returns(1000, 0.0015, 0.01, seed=7)), 1.5, 5000, 0.0004)
    assert ok.as_rejection_record("d")["deflated_sharpe"] is not None


def test_verdict_dataclass_defaults():
    v = HypothesisVerdict("x", 1, 1.0, 0.0, None, False)
    assert v.details == {} and v.rejection_reason is None
