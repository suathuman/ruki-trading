"""Characterization tests for src/analysis/pead.py.

compute_abnormal_returns is replaced by a deterministic series so every CAR
can be computed by hand; its own correctness is covered in
test_event_study_characterization.py.
"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import scipy.stats  # noqa: F401  (pre-import: first import is slow)

from src.analysis import pead
from src.analysis.pead import (
    DecileResult,
    PeadObservation,
    PeadResult,
    run_pead_study,
)
from src.utils.session_lookup import next_session_after, session_index

N = 300
DAYS = pd.bdate_range("2022-01-03", periods=N, tz="UTC")
LINEAR = np.arange(N, dtype=float) * 1e-4  # series[j] = j * 1e-4


def _install_series(monkeypatch, series: np.ndarray) -> pd.DataFrame:
    """Make every ticker's abnormal series equal `series` (aligned to DAYS)."""
    abnormal = pd.DataFrame({"ts": DAYS[: len(series)], "abnormal": series})
    monkeypatch.setattr(pead, "compute_abnormal_returns", lambda frame, bench: abnormal.copy())
    return pd.DataFrame({"ts": DAYS[: len(series)], "close": 1.0})


def _s(ticker: str, filed: date, sue: float, surprise: float = 0.1):
    return SimpleNamespace(ticker=ticker, filed=filed, sue=sue, surprise=surprise)


# --- observation construction: hand-computed CAR windows ----------------------


def test_cars_are_hand_computed_and_exclude_event_day(monkeypatch):
    frame = _install_series(monkeypatch, LINEAR)
    i = 100
    res = run_pead_study([_s("A", DAYS[i].date(), 1.0)], {"A": frame}, None)
    assert res.n == 1
    o = res.observations[0]
    assert o.event_day_car == pytest.approx(LINEAR[i])
    assert o.car_1 == pytest.approx(LINEAR[i + 1])
    assert o.car_5 == pytest.approx(LINEAR[i + 1 : i + 6].sum())
    assert o.car_20 == pytest.approx(LINEAR[i + 1 : i + 21].sum())
    assert o.car_60 == pytest.approx(LINEAR[i + 1 : i + 61].sum())
    # event-day return is NOT part of any drift horizon
    assert o.car_5 != pytest.approx(LINEAR[i : i + 5].sum())


def test_cars_do_not_depend_on_past_or_event_day_values(monkeypatch):
    """Perturb everything at or before the event day: CARs unchanged."""
    i = 100
    frame = _install_series(monkeypatch, LINEAR)
    base = run_pead_study([_s("A", DAYS[i].date(), 1.0)], {"A": frame}, None).observations[0]
    perturbed = LINEAR.copy()
    perturbed[: i + 1] += 5.0
    frame = _install_series(monkeypatch, perturbed)
    other = run_pead_study([_s("A", DAYS[i].date(), 1.0)], {"A": frame}, None).observations[0]
    assert (other.car_1, other.car_5, other.car_20, other.car_60) == pytest.approx(
        (base.car_1, base.car_5, base.car_20, base.car_60)
    )
    assert other.event_day_car != pytest.approx(base.event_day_car)


def test_end_of_series_guard_is_one_bar_conservative(monkeypatch):
    """CHARACTERIZATION: car_60 needs series[i+60], but the guard
    `i + 61 >= len(series)` also drops i = len-61 where i+60 exists.
    """
    frame = _install_series(monkeypatch, LINEAR)
    last_ok = N - 62
    dropped = N - 61
    res = run_pead_study(
        [_s("A", DAYS[last_ok].date(), 1.0), _s("A", DAYS[dropped].date(), 1.0)],
        {"A": frame},
        None,
    )
    assert [o.filed for o in res.observations] == [DAYS[last_ok].date()]
    assert dropped + 60 <= N - 1  # data for the dropped observation actually exists


def test_saturday_filing_maps_to_monday_and_first_car_is_tuesday(monkeypatch):
    frame = _install_series(monkeypatch, LINEAR)
    fri_idx = 104
    fri = DAYS[fri_idx].date()
    assert fri.weekday() == 4
    res = run_pead_study([_s("A", fri + timedelta(days=1), 1.0)], {"A": frame}, None)
    o = res.observations[0]
    assert o.event_day_car == pytest.approx(LINEAR[fri_idx + 1])  # Monday
    assert o.car_1 == pytest.approx(LINEAR[fri_idx + 2])  # Tuesday


def test_filing_before_data_start_is_skipped_not_piled_on_first_day(monkeypatch):
    frame = _install_series(monkeypatch, LINEAR)
    old = [_s("A", date(2012, 5, 1) + timedelta(days=k), 1.0) for k in range(10)]
    assert run_pead_study(old, {"A": frame}, None).n == 0


def test_filing_after_data_end_is_skipped(monkeypatch):
    frame = _install_series(monkeypatch, LINEAR)
    late = _s("A", DAYS[-1].date() + timedelta(days=30), 1.0)
    assert run_pead_study([late], {"A": frame}, None).n == 0


def test_nonfinite_sue_unknown_ticker_and_short_frame_skipped(monkeypatch):
    frame = _install_series(monkeypatch, LINEAR)
    d = DAYS[100].date()
    surprises = [
        _s("A", d, float("nan")),
        _s("A", d, float("inf")),
        _s("ZZZ", d, 1.0),
        _s("SHORT", d, 1.0),
        _s("A", d, 2.0),
    ]
    res = run_pead_study(surprises, {"A": frame, "SHORT": frame.iloc[:150], "NONE": None}, None)
    assert [(o.ticker, o.sue) for o in res.observations] == [("A", 2.0)]


def test_empty_abnormal_frame_skips_ticker(monkeypatch):
    monkeypatch.setattr(pead, "compute_abnormal_returns", lambda f, b: pd.DataFrame())
    frame = pd.DataFrame({"ts": DAYS, "close": 1.0})
    assert run_pead_study([_s("A", DAYS[100].date(), 1.0)], {"A": frame}, None).n == 0


# --- announcement timing vs trading session -----------------------------------


def test_after_close_gap_lands_in_car1_known_limitation(monkeypatch):
    """CHARACTERIZATION / KNOWN LIMITATION.

    PEAD sees only a *date*. For an after-close announcement on day D the
    first tradable bar is D+1's open, but the overnight gap is part of D+1's
    close-to-close return, which `car_1` (and car_5/20/60) include. A +5% gap
    on D+1 therefore shows up as 'drift', although it cannot be captured.
    """
    series = np.zeros(N)
    series[101] = 0.05  # gap + reaction printed in bar D+1
    frame = _install_series(monkeypatch, series)
    o = run_pead_study([_s("A", DAYS[100].date(), 1.0)], {"A": frame}, None).observations[0]
    assert o.event_day_car == 0.0
    assert o.car_1 == pytest.approx(0.05)
    assert o.car_60 == pytest.approx(0.05)


def test_pre_market_reaction_is_event_day_and_excluded(monkeypatch):
    """Pre-market on D: the reaction is bar D, excluded from every CAR."""
    series = np.zeros(N)
    series[100] = 0.05
    frame = _install_series(monkeypatch, series)
    o = run_pead_study([_s("A", DAYS[100].date(), 1.0)], {"A": frame}, None).observations[0]
    assert o.event_day_car == pytest.approx(0.05)
    assert o.car_1 == o.car_5 == o.car_20 == o.car_60 == 0.0


def test_session_index_same_day_vs_next_session_after():
    """session_index keeps the same day (pre-market semantics);
    next_session_after is the strictly later first tradable day (after-close)."""
    sessions = {date(2026, 3, 2): 0, date(2026, 3, 3): 1, date(2026, 3, 6): 2}
    assert session_index(sessions, date(2026, 3, 3)) == 1
    assert next_session_after(sessions, date(2026, 3, 2)) == date(2026, 3, 3)
    assert next_session_after(sessions, date(2026, 3, 3)) == date(2026, 3, 6)
    assert next_session_after(sessions, date(2026, 3, 6)) is None  # beyond data: no snapping
    assert next_session_after(sessions, date(2026, 2, 1)) is None  # lookahead is bounded


# --- decile assignment / long-short -------------------------------------------


def _make_study(monkeypatch, n=20, n_deciles=5, min_per=4, series=None):
    series = LINEAR if series is None else series
    frame = _install_series(monkeypatch, series)
    rows = [_s("A", DAYS[40 + 5 * k].date(), float(k)) for k in range(n)]
    return run_pead_study(rows, {"A": frame}, None, n_deciles=n_deciles, min_per_decile=min_per)


def test_decile_assignment_hand_computed(monkeypatch):
    res = _make_study(monkeypatch)
    assert res.n == 20
    assert [d.decile for d in res.deciles] == [1, 2, 3, 4, 5]
    assert all(d.n == 4 for d in res.deciles)
    # SUE 0..19, edges at pct 20/40/60/80 = 3.8, 7.6, 11.4, 15.2
    assert [d.mean_sue for d in res.deciles] == pytest.approx([1.5, 5.5, 9.5, 13.5, 17.5])
    deciles = [res._decile_of(o) for o in res.observations]
    assert deciles == [1] * 4 + [2] * 4 + [3] * 4 + [4] * 4 + [5] * 4


def test_decile_stats_match_manual_numbers(monkeypatch):
    res = _make_study(monkeypatch)
    d5 = res.deciles[-1]
    arr = np.array([LINEAR[40 + 5 * k + 1 : 40 + 5 * k + 21].sum() for k in range(16, 20)])
    assert d5.car_20["mean"] == pytest.approx(arr.mean())
    assert d5.car_20["t"] == pytest.approx(arr.mean() / (arr.std(ddof=1) / 2))
    assert d5.car_20["hit"] == 1.0 and d5.car_20["n"] == 4


def test_long_short_hand_computed_welch(monkeypatch):
    res = _make_study(monkeypatch)

    def car(k):
        i = 40 + 5 * k
        return LINEAR[i + 1 : i + 21].sum()

    top = np.array([car(k) for k in range(16, 20)])
    bot = np.array([car(k) for k in range(0, 4)])
    ls = res.long_short("car_20")
    se = np.sqrt(top.var(ddof=1) / 4 + bot.var(ddof=1) / 4)
    assert ls["mean"] == pytest.approx(top.mean() - bot.mean())
    assert ls["t"] == pytest.approx((top.mean() - bot.mean()) / se)
    assert ls["n"] == 8 and ls["n_top"] == 4 and ls["n_bottom"] == 4
    assert ls["mean"] > 0  # increasing series & SUE -> positive spread


def test_long_short_zero_when_flat_or_too_few(monkeypatch):
    res = _make_study(monkeypatch, series=np.full(N, 0.001))
    ls = res.long_short("car_5")
    assert ls["mean"] == pytest.approx(0.0) and ls["t"] == 0.0
    assert PeadResult().long_short() == {"mean": 0.0, "t": 0.0, "n": 0}


def test_not_enough_observations_gives_no_deciles(monkeypatch):
    res = _make_study(monkeypatch, n=19, n_deciles=5, min_per=4)
    assert res.n == 19 and res.deciles == []
    assert res.long_short() == {"mean": 0.0, "t": 0.0, "n": 0}
    assert res.is_monotonic is False


def test_decile_buckets_independent_of_filing_order(monkeypatch):
    frame = _install_series(monkeypatch, LINEAR)
    rows = [_s("A", DAYS[40 + 5 * k].date(), float(k)) for k in range(20)]
    a = run_pead_study(rows, {"A": frame}, None, n_deciles=5, min_per_decile=4)
    b = run_pead_study(rows[::-1], {"A": frame}, None, n_deciles=5, min_per_decile=4)
    assert [(d.decile, d.n, d.mean_sue) for d in a.deciles] == [
        (d.decile, d.n, d.mean_sue) for d in b.deciles
    ]


# --- monotonicity / render ------------------------------------------------------


def _decile_result(means):
    r = PeadResult(n_deciles=len(means))
    for k, m in enumerate(means, start=1):
        r.deciles.append(
            DecileResult(
                k, 30, float(k), {"mean": 0, "t": 0}, {"mean": m, "t": 0}, {"mean": 0, "t": 0}
            )
        )
    return r


def test_monotonicity_thresholds():
    inc = _decile_result([0.001 * k for k in range(1, 11)])
    rho, p = inc.monotonicity()
    assert rho == pytest.approx(1.0) and p < 1e-6
    assert inc.is_monotonic
    dec = _decile_result([-0.001 * k for k in range(1, 11)])
    assert dec.monotonicity()[0] == pytest.approx(-1.0) and not dec.is_monotonic
    assert not _decile_result([0.1, 0.3, 0.2, 0.4]).is_monotonic  # < 5 deciles
    assert _decile_result([0.1, 0.2]).monotonicity() == (0.0, 1.0)


def test_monotonic_gate_needs_both_rho_and_p():
    r = _decile_result([1, 3, 2, 5, 4])
    rho, p = r.monotonicity()
    assert rho == pytest.approx(0.8)
    assert p > 0.05
    assert r.is_monotonic is False


def test_pead_stat_filters_nonfinite_and_short():
    assert PeadResult._stat([1.0]) == {"mean": 0.0, "t": 0.0, "hit": 0.0, "n": 1}
    st = PeadResult._stat([0.1, float("nan"), -0.1, 0.3])
    assert st["n"] == 3 and st["mean"] == pytest.approx(0.1)
    assert PeadResult._stat([0.5, 0.5, 0.5])["t"] == 0.0  # exactly representable constants


@pytest.mark.xfail(
    strict=True,
    reason="BUG: src/analysis/pead.py:100 (`se > 0`) lets float noise through: a constant "
    "series [0.2]*3 has std ~1e-17, giving t ~ 1e16 instead of 0 (same code at "
    "event_study.py:112 and pead.py:132)",
)
def test_pead_stat_constant_series_has_zero_t():
    assert PeadResult._stat([0.2, 0.2, 0.2])["t"] == 0.0


@pytest.mark.xfail(
    strict=True,
    reason="BUG: src/analysis/pead.py:105-130 long_short() recomputes top/bottom from raw "
    "observations, so a top decile dropped by min_per_decile (n=3<4) still yields a "
    "long-short t-stat; the sample-size gate is bypassed",
)
def test_long_short_respects_min_per_decile_gate(monkeypatch):
    frame = _install_series(monkeypatch, LINEAR)
    sues = [0.0] * 9 + [10.0] * 8 + [100.0, 101.0, 102.0]
    rows = [_s("A", DAYS[40 + 5 * k].date(), s) for k, s in enumerate(sues)]
    res = run_pead_study(rows, {"A": frame}, None, n_deciles=5, min_per_decile=4)
    assert 5 not in [d.decile for d in res.deciles]  # D5 (n=3) was dropped ...
    assert res.long_short("car_20")["n"] == 0  # ... so no long-short should be reported


def test_render_empty_and_populated(monkeypatch):
    assert PeadResult().render() == "PEAD: gozlem yok"
    text = _make_study(monkeypatch).render()
    assert "n=20" in text and "LONG-SHORT (D5 - D1)" in text and "Monotonluk" in text


def test_observation_positive_surprise_flag():
    pos = PeadObservation("A", date(2024, 1, 2), 0.5, 0.1, 0, 0, 0, 0, 0)
    zero = PeadObservation("A", date(2024, 1, 2), 0.0, 0.0, 0, 0, 0, 0, 0)
    assert pos.is_positive_surprise and not zero.is_positive_surprise
