"""Characterization tests for src/features/structure.py.

Focus: hand-computed swings / support-resistance / gap classes, and the
no-lookahead contract (bars after `as_of` must never change what is known
at `as_of`).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.features.structure import (
    GapType,
    SwingPoint,
    SwingType,
    classify_gap,
    confirmed_swings,
    find_swings,
    structure_state,
    support_resistance,
)


def _bars(highs, lows=None) -> pd.DataFrame:
    highs = np.asarray(highs, dtype=float)
    lows = np.asarray(lows if lows is not None else highs - 1.0, dtype=float)
    mid = (highs + lows) / 2
    return pd.DataFrame({"open": mid, "high": highs, "low": lows, "close": mid})


def _random_bars(n: int, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(0, 1.0, n))
    spread = np.abs(rng.normal(0.5, 0.2, n))
    return pd.DataFrame(
        {"open": close, "high": close + spread, "low": close - spread, "close": close}
    )


def _scramble_from(df: pd.DataFrame, start: int, seed: int = 99) -> pd.DataFrame:
    """Replace every bar with index >= start by unrelated random bars."""
    out = df.copy()
    rng = np.random.default_rng(seed)
    n = len(df) - start
    close = 50 + np.cumsum(rng.normal(0, 3.0, n))
    spread = np.abs(rng.normal(1.0, 0.5, n))
    out.loc[start:, "open"] = close
    out.loc[start:, "close"] = close
    out.loc[start:, "high"] = close + spread
    out.loc[start:, "low"] = close - spread
    return out


# --- find_swings: hand-computed -------------------------------------------


def test_find_swings_hand_computed_high_and_low():
    # left=right=2.  Bar 3 is the unique peak, bar 8 the unique trough.
    highs = [10, 11, 12, 15, 12, 11, 10, 9, 8, 9, 10, 11, 12]
    lows = [h - 1 for h in highs]
    lows[8] = 3  # deep trough
    swings = find_swings(_bars(highs, lows), left=2, right=2)
    assert SwingPoint(3, 15.0, SwingType.HIGH) in swings
    assert SwingPoint(8, 3.0, SwingType.LOW) in swings
    assert [s.index for s in swings] == sorted(s.index for s in swings)


def test_find_swings_edges_are_never_swings():
    """First `left` and last `right` bars cannot be fractals."""
    highs = [20, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 20]
    swings = find_swings(_bars(highs), left=3, right=3)
    assert all(3 <= s.index < len(highs) - 3 for s in swings)


def test_find_swings_flat_highs_yield_none():
    assert find_swings(_bars([10.0] * 15, [9.0] * 15), left=3, right=3) == []


def test_find_swings_plateau_keeps_only_first_bar():
    """Two equal highs: argmax picks the first occurrence -> only it qualifies."""
    highs = [1, 2, 3, 9, 9, 3, 2, 1, 1, 1]
    swings = [s for s in find_swings(_bars(highs), left=2, right=2) if s.kind is SwingType.HIGH]
    assert [s.index for s in swings] == [3]


def test_find_swings_outside_bar_loses_its_low():
    """CHARACTERIZATION: a bar that is both a fractal high and a fractal low
    (outside bar) is recorded only as HIGH; the `elif` drops the LOW.
    """
    highs = [10, 10, 10, 20, 10, 10, 10, 10]
    lows = [9, 9, 9, 1, 9, 9, 9, 9]
    swings = find_swings(_bars(highs, lows), left=2, right=2)
    at3 = [s for s in swings if s.index == 3]
    assert [s.kind for s in at3] == [SwingType.HIGH]


# --- confirmed_swings: delay + lookahead -----------------------------------


def test_confirmed_swing_appears_exactly_right_bars_later():
    highs = [10, 11, 12, 15, 12, 11, 10, 9, 8, 9]
    df = _bars(highs)
    right = 2
    assert not [s for s in confirmed_swings(df, as_of=4, left=2, right=right) if s.index == 3]
    assert [s for s in confirmed_swings(df, as_of=5, left=2, right=right) if s.index == 3]


def test_confirmed_swings_equal_find_swings_at_series_end():
    df = _random_bars(80, seed=1)
    assert confirmed_swings(df, as_of=len(df) - 1) == find_swings(df)


def test_confirmed_swings_ignore_future_bars():
    """Scramble bars > t: the swings known at t must not change."""
    df = _random_bars(120, seed=3)
    for t in (20, 37, 60, 85, 110):
        scrambled = _scramble_from(df, t + 1)
        assert confirmed_swings(scrambled, t) == confirmed_swings(df, t), f"leak at t={t}"


def test_unconfirmed_find_swings_does_change_with_future_bars():
    """Control: find_swings (no confirmation) *does* react to later bars."""
    df = _random_bars(120, seed=3)
    scrambled = _scramble_from(df, 61)
    assert find_swings(scrambled) != find_swings(df)


def test_support_resistance_ignores_future_bars():
    df = _random_bars(200, seed=5)
    found: list[bool] = []
    for t in (60, 100, 150):
        base = support_resistance(df, t, lookback=80, tolerance_pct=0.03, min_touches=2)
        other = support_resistance(
            _scramble_from(df, t + 1), t, lookback=80, tolerance_pct=0.03, min_touches=2
        )
        assert base == other, f"S/R leaked future bars at t={t}"
        found.append(bool(base["support"] or base["resistance"]))
    assert any(found), "control: S/R must be non-empty somewhere or the test is vacuous"


# --- structure_state --------------------------------------------------------


def _sw(*items):
    return [SwingPoint(i, p, k) for i, (p, k) in enumerate(items)]


H, L = SwingType.HIGH, SwingType.LOW


def test_structure_state_classes():
    up = _sw((10, H), (5, L), (12, H), (6, L))
    down = _sw((12, H), (6, L), (10, H), (5, L))
    side = _sw((12, H), (6, L), (13, H), (5, L))  # HH + LL
    assert structure_state(up) == "uptrend"
    assert structure_state(down) == "downtrend"
    assert structure_state(side) == "sideways"


def test_structure_state_undefined_with_too_few_swings():
    assert structure_state([]) == "undefined"
    assert structure_state(_sw((10, H), (5, L), (12, H))) == "undefined"


def test_structure_state_equal_levels_is_sideways():
    assert structure_state(_sw((10, H), (5, L), (10, H), (5, L))) == "sideways"


def test_structure_state_uses_only_last_two_of_each_kind():
    swings = _sw((1, H), (0.5, L), (20, H), (10, L), (15, H), (12, L), (14, H), (13, L))
    # last two highs 15 -> 14 (lower), last two lows 12 -> 13 (higher)
    assert structure_state(swings) == "sideways"


# --- support_resistance: hand computed --------------------------------------


def _dip_frame(dips: dict[int, float], n: int = 60, peaks: dict[int, float] | None = None):
    highs = np.full(n, 21.0)
    lows = np.full(n, 20.0)
    for i, p in dips.items():
        lows[i] = p
    for i, p in (peaks or {}).items():
        highs[i] = p
    return _bars(highs, lows)


def test_support_clusters_nearby_lows_and_drops_single_touch():
    # Lows 10.00 and 10.05 are 0.5% apart (<=1%) -> one level 10.025.
    # 11.0 is a lone touch -> dropped.
    df = _dip_frame({10: 10.0, 20: 10.05, 30: 11.0})
    out = support_resistance(df, as_of=len(df) - 1, lookback=120)
    assert out["support"] == [pytest.approx(10.025)]
    assert out["resistance"] == []


def test_resistance_cluster_and_min_touches():
    df = _dip_frame({}, peaks={10: 30.0, 20: 30.1, 30: 30.2, 40: 35.0})
    out = support_resistance(df, as_of=len(df) - 1, lookback=120, min_touches=3)
    assert out["resistance"] == [pytest.approx(30.1)]
    out2 = support_resistance(df, as_of=len(df) - 1, lookback=120, min_touches=2)
    assert out2["resistance"] == [pytest.approx(30.1)]  # 35.0 is still a single touch


def test_support_resistance_tolerance_boundary():
    # 10.0 vs 10.2 differ by 2% -> two separate single-touch clusters at 1%
    df = _dip_frame({10: 10.0, 20: 10.2})
    assert support_resistance(df, len(df) - 1, tolerance_pct=0.01)["support"] == []
    assert support_resistance(df, len(df) - 1, tolerance_pct=0.03)["support"] == [
        pytest.approx(10.1)
    ]


def test_support_resistance_unconfirmed_trailing_dip_excluded():
    """A dip within the last `right`(=3) bars is not yet a confirmed swing."""
    df = _dip_frame({10: 10.0, 20: 10.0, 57: 10.0})  # n=60 -> bar 57 has only 2 bars after
    out = support_resistance(df, as_of=59)
    assert out["support"] == [pytest.approx(10.0)]
    # The same dip, once 3 bars have printed after it, becomes the third touch.
    df2 = _dip_frame({10: 10.0, 20: 10.0, 57: 10.0}, n=61)
    assert support_resistance(df2, as_of=60)["support"] == [pytest.approx(10.0)]


def test_support_resistance_lookback_excludes_old_swings():
    df = _dip_frame({5: 10.0, 10: 10.0, 80: 12.0, 85: 12.0}, n=100)
    full = support_resistance(df, 99, lookback=120)
    assert full["support"] == [pytest.approx(10.0), pytest.approx(12.0)]
    recent = support_resistance(df, 99, lookback=30)  # window starts at bar 69
    assert recent["support"] == [pytest.approx(12.0)]


def test_support_resistance_short_window_returns_empty():
    df = _dip_frame({}, n=60)
    assert support_resistance(df, as_of=8) == {"support": [], "resistance": []}


def test_support_resistance_as_of_is_inclusive_but_not_beyond():
    """Bars after as_of are invisible even if they hold a perfect level."""
    df = _dip_frame({10: 10.0, 20: 10.0, 40: 10.0}, n=60)
    assert support_resistance(df, as_of=30)["support"] == [pytest.approx(10.0)]
    only_two = support_resistance(df, as_of=30, min_touches=3)
    assert only_two["support"] == []


# --- classify_gap -----------------------------------------------------------


def _gap_frame(open_today: float, n: int = 40, closes: np.ndarray | None = None):
    close = np.full(n, 100.0) if closes is None else closes.copy()
    opens = close.copy()
    opens[-1] = open_today
    return pd.DataFrame({"open": opens, "high": opens + 1, "low": opens - 1, "close": close})


def _atr(n: int = 40, value: float = 2.0) -> pd.Series:
    return pd.Series(np.full(n, value))


@pytest.mark.parametrize(
    ("open_today", "trend", "expected"),
    [
        (100.5, "uptrend", GapType.NONE),  # gap 0.5 < 0.5*atr(=1.0)
        (101.5, "uptrend", GapType.COMMON),  # 1.0 <= gap < 2.0
        (103.0, "sideways", GapType.BREAKAWAY),
        (103.0, "undefined", GapType.BREAKAWAY),
        (103.0, "uptrend", GapType.RUNAWAY),
        (97.0, "downtrend", GapType.RUNAWAY),
        (97.0, "uptrend", GapType.BREAKAWAY),  # against the trend
        (103.0, "downtrend", GapType.BREAKAWAY),
    ],
)
def test_classify_gap_table(open_today, trend, expected):
    # atr = 2.0: NONE below 1.0, COMMON in [1.0, 2.0), else trend logic.
    df = _gap_frame(open_today)
    assert classify_gap(df, len(df) - 1, _atr(), trend) is expected


def test_classify_gap_threshold_boundaries():
    df = _gap_frame(101.0)  # gap == 1.0 == 0.5*atr -> not < threshold -> COMMON
    assert classify_gap(df, 39, _atr(), "uptrend") is GapType.COMMON
    df = _gap_frame(102.0)  # gap == 2.0 == 1.0*atr -> not < atr -> trend logic
    assert classify_gap(df, 39, _atr(), "uptrend") is GapType.RUNAWAY


def test_classify_gap_exhaustion_after_extended_run():
    closes = np.full(40, 100.0)
    closes[19:39] = 100 * 1.30  # +30% vs 20 bars earlier at index-1
    closes[:19] = 100.0
    df = _gap_frame(135.0, closes=closes)
    # prev_close = closes[38] = 130, open 135 -> gap 5 >= atr 2
    assert classify_gap(df, 39, _atr(), "uptrend") is GapType.EXHAUSTION
    # Same gap against the trend is still a reversal-type BREAKAWAY, not exhaustion.
    df_dn = _gap_frame(125.0, closes=closes)
    assert classify_gap(df_dn, 39, _atr(), "uptrend") is GapType.BREAKAWAY


def test_classify_gap_guards():
    df = _gap_frame(110.0)
    assert classify_gap(df, 0, _atr(), "uptrend") is GapType.NONE
    assert classify_gap(df, 40, _atr(), "uptrend") is GapType.NONE
    nan_atr = _atr()
    nan_atr.iloc[38] = np.nan
    assert classify_gap(df, 39, nan_atr, "uptrend") is GapType.NONE
    assert classify_gap(df, 39, _atr(value=0.0), "uptrend") is GapType.NONE


def test_classify_gap_uses_only_prior_close_atr_and_todays_open():
    """Today's high/low/close and tomorrow's anything must not matter."""
    df = _gap_frame(103.0)
    base = classify_gap(df, 39, _atr(), "uptrend")
    mutated = df.copy()
    mutated.loc[39, ["high", "low", "close"]] = [500.0, 1.0, 321.0]
    atr = _atr()
    atr.iloc[39] = 999.0  # today's ATR is not yet known
    assert classify_gap(mutated, 39, atr, "uptrend") is base
