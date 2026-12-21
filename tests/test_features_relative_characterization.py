"""Characterization tests for src/features/relative.py."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from src.features.relative import (
    CorrelationSnapshot,
    correlation_matrix,
    effective_leverage,
    relative_strength,
    rolling_beta,
    sector_exposure,
)


def _s(vals, start="2026-01-02", freq="B", name=None):  # noqa: ANN001
    return pd.Series(
        vals, index=pd.bdate_range(start, periods=len(vals), freq=freq), name=name, dtype=float
    )


# --- relative_strength ----------------------------------------------


def test_relative_strength_is_symbol_minus_benchmark_return():
    sym = _s([100, 110, 121])
    bench = _s([100, 100, 110])
    rs = relative_strength(sym, bench, period=1)
    assert math.isnan(rs.iloc[0])
    assert rs.iloc[1] == pytest.approx(0.10 - 0.0)
    assert rs.iloc[2] == pytest.approx(0.10 - 0.10)


def test_relative_strength_outperformance_in_bull_market_is_zero_when_equal():
    px = _s(np.linspace(100, 200, 40))
    rs = relative_strength(px, px.copy(), period=20).dropna()
    assert (rs.abs() < 1e-12).all()


def test_relative_strength_aligns_by_date_and_drops_benchmark_holes():
    """Inner join: a day missing from the benchmark vanishes for BOTH series,
    so `period` counts shared rows, not calendar sessions."""
    sym = _s([100, 101, 102, 103, 104, 105])
    bench = sym.drop(sym.index[2]) * 0 + 50.0  # flat benchmark, one day missing
    rs = relative_strength(sym, bench, period=2)
    assert list(rs.index) == list(bench.index)
    # aligned closes: 100, 101, 103, 104, 105 -> row 2 looks 2 SHARED rows back (100), not 2 sessions
    assert rs.iloc[2] == pytest.approx(103 / 100 - 1)


def test_relative_strength_misordered_inputs_use_index_not_position():
    sym = _s([100, 105, 110])
    bench = _s([100, 100, 100])
    shuffled = bench.iloc[::-1]
    a = relative_strength(sym, bench, period=1)
    b = relative_strength(sym, shuffled, period=1)
    # concat(join=inner) aligns on label; order of result follows the first index
    pd.testing.assert_series_equal(a, b.reindex(a.index), check_names=False)


def test_relative_strength_no_overlap_is_empty():
    sym = _s([1, 2, 3], start="2026-01-02")
    bench = _s([1, 2, 3], start="2027-01-04")
    assert relative_strength(sym, bench, period=1).empty


def test_relative_strength_has_no_lookahead():
    """Value at t must be identical when the future is truncated."""
    rng = np.random.default_rng(1)
    sym = _s(100 * np.cumprod(1 + rng.normal(0, 0.01, 80)))
    bench = _s(100 * np.cumprod(1 + rng.normal(0, 0.01, 80)))
    full = relative_strength(sym, bench, 10)
    cut = relative_strength(sym.iloc[:50], bench.iloc[:50], 10)
    pd.testing.assert_series_equal(full.iloc[:50], cut)


def test_relative_strength_nan_close_is_silently_forward_filled():
    """CHARACTERIZATION: pandas pct_change pads NaN, so a missing symbol close
    yields a 0% return for that day instead of NaN (stale data hides)."""
    sym = _s([100, np.nan, 110])
    bench = _s([100, 100, 100])
    rs = relative_strength(sym, bench, period=1)
    assert rs.iloc[1] == pytest.approx(0.0)
    assert rs.iloc[2] == pytest.approx(0.10)


# --- rolling_beta ----------------------------------------------------


def _rets(n, seed=0):  # noqa: ANN001
    return np.random.default_rng(seed).normal(0, 0.01, n)


def _px(r):  # noqa: ANN001
    return _s(100 * np.cumprod(1 + r))


def test_rolling_beta_of_benchmark_against_itself_is_about_one():
    b = _px(_rets(120))
    beta = rolling_beta(b, b, window=60).dropna()
    # cov uses ddof=1, var ddof=0 -> n/(n-1) bias, see xfail below
    assert beta.iloc[-1] == pytest.approx(1.0, rel=0.03)


def test_rolling_beta_leveraged_series_is_about_double():
    r = _rets(120, seed=3)
    beta = rolling_beta(_px(2 * r), _px(r), window=60)
    assert beta.iloc[-1] == pytest.approx(2.0, rel=0.03)


@pytest.mark.xfail(
    strict=True,
    reason="BUG: rolling_beta divides cov(ddof=1) by var(ddof=0); beta is inflated by n/(n-1) "
    "(~1.7% at window=60). src/features/relative.py:36",
)
def test_rolling_beta_is_exact_for_perfectly_scaled_series():
    r = _rets(120, seed=3)
    beta = rolling_beta(_px(2 * r), _px(r), window=60)
    # px(2r) vs px(r): pct_change recovers 2r and r exactly
    assert beta.iloc[-1] == pytest.approx(2.0, rel=1e-6)


def test_rolling_beta_constant_benchmark_is_nan_not_inf():
    sym = _px(_rets(100))
    bench = _s([100.0] * 100)
    beta = rolling_beta(sym, bench, window=30)
    assert beta.isna().all()


def test_rolling_beta_min_periods_half_window():
    r = _rets(40, seed=5)
    beta = rolling_beta(_px(r), _px(_rets(40, seed=6)), window=20)
    # first return row is dropped; min_periods=10 -> first value at 10th return row
    assert beta.iloc[:9].isna().all() and not math.isnan(beta.iloc[9])


def test_rolling_beta_no_lookahead():
    sym, bench = _px(_rets(100, 1)), _px(_rets(100, 2))
    full = rolling_beta(sym, bench, 30)
    cut = rolling_beta(sym.iloc[:70], bench.iloc[:70], 30)
    pd.testing.assert_series_equal(full.iloc[: len(cut)], cut)


# --- correlation_matrix / CorrelationSnapshot ------------------------


def test_correlation_matrix_empty_input():
    snap = correlation_matrix({})
    assert snap.tickers == [] and snap.matrix.empty
    assert snap.average_pairwise() == 0.0 and snap.max_correlation_with("X", ["Y"]) == 0.0


def test_correlation_matrix_uses_returns_not_levels():
    """Two series with the same upward trend but independent noise are NOT
    perfectly correlated in returns."""
    a = _px(_rets(100, 1) + 0.002)
    b = _px(_rets(100, 2) + 0.002)
    snap = correlation_matrix({"A": a, "B": b}, window=60, min_periods=30)
    assert abs(snap.pairwise("A", "B")) < 0.5
    assert snap.pairwise("A", "A") == pytest.approx(1.0)


def test_correlation_matrix_perfect_and_inverse():
    r = _rets(80, 4)
    snap = correlation_matrix({"A": _px(r), "B": _px(2 * r), "C": _px(-r)}, window=60)
    assert snap.pairwise("A", "B") == pytest.approx(1.0)
    assert snap.pairwise("A", "C") == pytest.approx(-1.0)
    assert snap.window == 60 and snap.tickers == ["A", "B", "C"]


def test_correlation_matrix_insufficient_history_is_nan_then_none():
    snap = correlation_matrix({"A": _px(_rets(10, 1)), "B": _px(_rets(10, 2))}, min_periods=30)
    assert snap.pairwise("A", "B") is None


def test_pairwise_unknown_ticker_is_none():
    snap = correlation_matrix({"A": _px(_rets(60, 1)), "B": _px(_rets(60, 2))})
    assert snap.pairwise("A", "ZZZ") is None and snap.pairwise("ZZZ", "A") is None


def test_average_pairwise_neutral_below_two_and_ignores_nan():
    m = pd.DataFrame(
        [[1, 0.8, np.nan], [0.8, 1, 0.4], [np.nan, 0.4, 1]],
        index=["A", "B", "C"],
        columns=["A", "B", "C"],
    )
    s = CorrelationSnapshot(["A", "B", "C"], m, 60)
    assert s.average_pairwise() == pytest.approx(0.6)  # (0.8+0.4)/2, NaN skipped
    assert s.average_pairwise(["A"]) == 0.0
    assert s.average_pairwise(["A", "ZZZ"]) == 0.0  # unknown names dropped -> <2


def test_max_correlation_uses_max_not_mean_and_ignores_unknown():
    m = pd.DataFrame(
        [[1, 0.99, 0.1], [0.99, 1, 0.1], [0.1, 0.1, 1]],
        index=["A", "B", "C"],
        columns=["A", "B", "C"],
    )
    s = CorrelationSnapshot(["A", "B", "C"], m, 60)
    assert s.max_correlation_with("A", ["B", "C", "NOPE"]) == pytest.approx(0.99)
    assert s.max_correlation_with("A", []) == 0.0


def test_max_correlation_all_negative_returns_least_negative():
    """CHARACTERIZATION: max over negatives stays negative (hedges are not
    clipped to 0)."""
    m = pd.DataFrame([[1, -0.5], [-0.5, 1]], index=["A", "B"], columns=["A", "B"])
    assert CorrelationSnapshot(["A", "B"], m, 60).max_correlation_with("A", ["B"]) == -0.5


# --- effective_leverage / sector_exposure ---------------------------


def test_effective_leverage_section_11_3_example():
    # 3 positions, each 2x of equity/3 -> gross 2.0; corr .9 -> penalty 1+.9*2*.5=1.9
    assert effective_leverage({"A": 2000, "B": 2000, "C": 2000}, 3000.0, 0.9) == pytest.approx(
        6000 / 3000 * 1.9
    )


def test_effective_leverage_edges():
    assert effective_leverage({"A": 1}, 0.0, 0.5) == float("inf")
    assert effective_leverage({"A": 1}, -5.0, 0.5) == float("inf")
    assert effective_leverage({}, 1000.0, 0.9) == 0.0
    assert effective_leverage({"A": 1000}, 1000.0, 0.9) == pytest.approx(1.0)  # n=1 no penalty
    # negative correlation never reduces below gross
    assert effective_leverage({"A": 500, "B": 500}, 1000.0, -0.9) == pytest.approx(1.0)
    # shorts count by absolute notional
    assert effective_leverage({"A": -500, "B": 500}, 1000.0, 0.0) == pytest.approx(1.0)


def test_sector_exposure_sums_absolute_and_unknown_bucket():
    out = sector_exposure({"A": 100, "B": -50, "C": 30}, {"A": "tech", "B": "tech"})
    assert out == {"tech": 150.0, "unknown": 30.0}
    assert sector_exposure({}, {}) == {}
