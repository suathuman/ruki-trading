"""Characterization tests for src/analysis/event_study.py.

Abnormal returns / CARs are checked against hand-built synthetic data and an
independent numpy oracle (np.cov), and the rolling beta is checked for
lookahead.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from src.analysis.event_study import (
    EventStudyResult,
    EventWindow,
    compare_to_placebo,
    compute_abnormal_returns,
    conditional_study,
    run_event_study,
    run_placebo_study,
    study_by_item,
)
from src.data.news.edgar_historical import EventCalendar, Filing

N = 260
DAYS = pd.bdate_range("2023-01-02", periods=N, tz="UTC")


def _frame(rets: np.ndarray, volume: np.ndarray | None = None) -> pd.DataFrame:
    close = 100.0 * np.cumprod(1.0 + rets)
    return pd.DataFrame(
        {
            "ts": DAYS[: len(rets)],
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": np.full(len(rets), 1000.0) if volume is None else volume,
        }
    )


def _bench_rets(n: int = N, seed: int = 4) -> np.ndarray:
    rets = np.random.default_rng(seed).normal(0.0, 0.01, n)
    rets[0] = 0.0
    return rets


def _oracle_abnormal(r: np.ndarray, b: np.ndarray, window: int) -> np.ndarray:
    """abnormal[t] = r[t] - beta[t]*b[t]; beta from the `window` returns BEFORE t.

    Rows are aligned to the frame (row 0 has no return). Returns array for rows 1..n-1.
    """
    out = []
    for t in range(1, len(r)):
        if t - window >= 1:
            rr, bb = r[t - window : t], b[t - window : t]
            var = np.var(bb, ddof=1)
            beta = float(np.clip(np.cov(rr, bb)[0, 1] / var, -3, 3)) if var > 0 else 1.0
        else:
            beta = 1.0
        out.append(r[t] - beta * b[t])
    return np.array(out)


# --- compute_abnormal_returns ------------------------------------------------


def test_abnormal_matches_independent_oracle():
    b = _bench_rets()
    rng = np.random.default_rng(8)
    r = 1.5 * b + rng.normal(0, 0.004, N)
    r[0] = 0.0
    out = compute_abnormal_returns(_frame(r), _frame(b), beta_window=120)
    # frame close-based returns equal r exactly (compounded), row0 NaN dropped
    np.testing.assert_allclose(out["abnormal"].to_numpy(), _oracle_abnormal(r, b, 120), atol=1e-9)
    assert len(out) == N - 1


def test_abnormal_exact_beta_recovered_and_event_spike_is_exact():
    """r = 2*b + spike on day k; with 20-day beta fully estimated before k,
    abnormal[k] == spike (to float precision) and the days before are ~0."""
    b = _bench_rets(80, seed=2)
    r = 2.0 * b
    k = 50
    r[k] += 0.05
    out = compute_abnormal_returns(_frame(r), _frame(b), beta_window=20)
    ab = out.set_index(pd.to_datetime(out["ts"]))["abnormal"]
    assert ab.iloc[k - 1] == pytest.approx(0.05, abs=1e-9)  # out is shifted by one row
    pre = out["abnormal"].to_numpy()[21 : k - 1]  # beta=2 estimated, no spike yet
    assert np.max(np.abs(pre)) < 1e-9


def test_beta_excludes_event_day_itself():
    """A spike on day k must not move beta[k]; it may move beta[k+1]."""
    b = _bench_rets(80, seed=2)
    r = 2.0 * b
    base = compute_abnormal_returns(_frame(r), _frame(b), beta_window=20)
    k = 50
    r2 = r.copy()
    r2[k] += 0.05
    spiked = compute_abnormal_returns(_frame(r2), _frame(b), beta_window=20)
    i = k - 1  # row of day k in the output (row 0 dropped)
    assert spiked["beta"].iloc[i] == pytest.approx(base["beta"].iloc[i])
    assert spiked["beta"].iloc[i + 1] != pytest.approx(base["beta"].iloc[i + 1], abs=1e-6)


def test_abnormal_never_uses_future_prices():
    """Scramble prices after t: abnormal returns up to t are unchanged."""
    b = _bench_rets()
    rng = np.random.default_rng(11)
    r = 1.2 * b + rng.normal(0, 0.005, N)
    r[0] = 0.0
    base = compute_abnormal_returns(_frame(r), _frame(b))
    t = 200
    r2, b2 = r.copy(), b.copy()
    r2[t + 1 :] = rng.normal(0.02, 0.05, N - t - 1)
    b2[t + 1 :] = rng.normal(-0.01, 0.04, N - t - 1)
    other = compute_abnormal_returns(_frame(r2), _frame(b2))
    np.testing.assert_allclose(
        base["abnormal"].to_numpy()[:t], other["abnormal"].to_numpy()[:t], atol=1e-12
    )
    np.testing.assert_allclose(
        base["beta"].to_numpy()[:t], other["beta"].to_numpy()[:t], atol=1e-12
    )


def test_beta_is_clipped_and_defaults_to_one_without_history():
    b = _bench_rets()
    r = 10.0 * b  # true beta 10 -> clipped to 3
    r[0] = 0.0
    out = compute_abnormal_returns(_frame(r), _frame(b), beta_window=120)
    assert out["beta"].iloc[0] == 1.0  # no history yet
    assert out["beta"].iloc[-1] == pytest.approx(3.0)


def test_zero_benchmark_variance_falls_back_to_beta_one():
    b = np.zeros(N)
    r = _bench_rets(seed=9)
    out = compute_abnormal_returns(_frame(r), _frame(b))
    assert (out["beta"] == 1.0).all()


def test_abnormal_inner_joins_on_timestamp():
    b = _bench_rets()
    stock = _frame(b)
    bench = _frame(b).iloc[10:].reset_index(drop=True)  # benchmark starts later
    out = compute_abnormal_returns(stock, bench, beta_window=20)
    assert pd.to_datetime(out["ts"]).min() > DAYS[10]


# --- EventWindow / EventStudyResult hand-computed ------------------------------


def _win(returns, pre=2, post=3, vr=1.0):
    return EventWindow(
        "X", date(2024, 1, 2), ("2.02",), np.array(returns, dtype=float), pre, post, vr
    )


def test_event_window_drift_and_signed_drift_hand_computed():
    w = _win([0.01, 0.02, 0.04, 0.01, 0.02, 0.03])  # pre=2 -> t0 = 0.04
    assert w.event_day_return == pytest.approx(0.04)
    assert w.drift(1) == pytest.approx(0.01)
    assert w.drift(2) == pytest.approx(0.03)
    assert w.drift(99) == pytest.approx(0.06)  # clipped to the window end
    assert w.signed_drift_5d == pytest.approx(0.06)
    neg = _win([0.0, 0.0, -0.04, 0.01, 0.02, 0.03])
    assert neg.signed_drift_5d == pytest.approx(-0.06)  # continuation sign flips


def test_event_window_zero_event_return_counts_as_positive_direction():
    w = _win([0.0, 0.0, 0.0, 0.02, 0.0, 0.0])
    assert w.signed_drift_5d == pytest.approx(0.02)


def test_event_window_drift_empty_tail():
    assert _win([0.0, 0.0, 0.1]).drift(5) == 0.0


def test_mean_car_hand_computed():
    study = EventStudyResult("t", pre_days=1, post_days=2)
    study.windows = [_win([0.0, 0.02, 0.04, 0.0], 1, 2), _win([0.0, 0.04, 0.0, 0.02], 1, 2)]
    # mean per day = [0, .03, .02, .01] -> cumsum
    np.testing.assert_allclose(study.mean_car(), [0.0, 0.03, 0.05, 0.06])
    assert EventStudyResult("e").mean_car().size == 0


def test_stat_hand_computed_t_and_hit_rate():
    vals = [0.01, 0.03, -0.01, 0.05]
    st = EventStudyResult("x")._stat(vals)
    arr = np.array(vals)
    assert st["mean"] == pytest.approx(0.02)
    assert st["t_stat"] == pytest.approx(arr.mean() / (arr.std(ddof=1) / 2))
    assert st["hit_rate"] == pytest.approx(0.75)
    assert st["n"] == 4


def test_stat_filters_nonfinite_and_handles_degenerate():
    s = EventStudyResult("x")
    assert s._stat([0.01, float("nan"), float("inf")]) == {
        "mean": 0.0,
        "t_stat": 0.0,
        "hit_rate": 0.0,
        "n": 1,
    }
    assert s._stat([0.5, 0.5, 0.5])["t_stat"] == 0.0  # exactly representable constants


@pytest.mark.xfail(
    strict=True,
    reason="BUG: src/analysis/event_study.py:112 (`se > 0`) lets float noise through: a "
    "constant series [0.2]*3 gives t ~ 1e16 instead of 0",
)
def test_stat_constant_series_has_zero_t():
    assert EventStudyResult("x")._stat([0.2, 0.2, 0.2])["t_stat"] == 0.0


def _drift_study(n: int, drift: float, jitter: float = 0.001) -> EventStudyResult:
    study = EventStudyResult("d", pre_days=1, post_days=5)
    for i in range(n):
        j = jitter * ((i % 5) - 2)
        study.windows.append(_win([0, 0.03, drift + j, drift - j, drift, drift, drift, 0], 1, 6))
    return study


def test_has_drift_requires_30_events_and_large_t():
    assert _drift_study(30, 0.01).has_drift is True
    assert _drift_study(29, 0.01).has_drift is False  # sample-size gate
    assert _drift_study(40, 0.0).has_drift is False  # no drift -> no significance


def test_has_drift_requires_abs_t_above_two():
    weak = EventStudyResult("w", pre_days=1, post_days=5)
    rng = np.random.default_rng(0)
    for _ in range(50):
        weak.windows.append(_win([0, 0.02, *rng.normal(0, 0.02, 6)], 1, 6))
    t = abs(weak.signed_drift_stats(5)["t_stat"])
    assert weak.has_drift == (t > 2.0)


def test_negative_drift_with_positive_event_day_is_also_flagged():
    """|t| is used: significant reversal counts as 'drift' too."""
    study = EventStudyResult("rev", pre_days=1, post_days=5)
    for i in range(35):
        study.windows.append(
            _win([0, 0.03, -0.01 + 0.0005 * (i % 3), -0.01, -0.01, -0.01, -0.01, 0], 1, 6)
        )
    assert study.signed_drift_stats(5)["mean"] < 0
    assert study.has_drift is True


def test_render_and_empty_render():
    assert EventStudyResult("zz").render() == "zz: olay yok"
    text = _drift_study(35, 0.01).render()
    assert "n=35" in text and "IKINCI DALGA VAR" in text
    assert "ikinci" not in _drift_study(35, 0.0).render().lower()


def test_conditional_study_thresholds_are_inclusive_and_both_required():
    study = EventStudyResult("s", pre_days=1, post_days=2)
    study.windows = [
        _win([0, 0.02, 0, 0], 1, 2, vr=2.0),  # both exactly at threshold -> keep
        _win([0, 0.0199, 0, 0], 1, 2, vr=5.0),  # move just under
        _win([0, 0.05, 0, 0], 1, 2, vr=1.99),  # volume just under
        _win([0, -0.03, 0, 0], 1, 2, vr=3.0),  # |move| used -> keep
    ]
    out = conditional_study(study)
    assert out.n == 2
    assert {w.event_day_return for w in out.windows} == {0.02, -0.03}
    assert out.pre_days == 1 and out.post_days == 2
    assert "hareket>%2" in out.label and "hacim>2x" in out.label


def test_compare_to_placebo_welch_hand_computed():
    ev, pl = EventStudyResult("e", 1, 2), EventStudyResult("p", 1, 2)
    ev_vals = [0.04, 0.06, 0.05, 0.07]
    pl_vals = [0.01, 0.02, -0.01, 0.00]
    ev.windows = [_win([0, 0, v, 0], 1, 2) for v in ev_vals]
    pl.windows = [_win([0, 0, v, 0], 1, 2) for v in pl_vals]
    e, p = np.array(ev_vals), np.array(pl_vals)
    se = np.sqrt(e.var(ddof=1) / 4 + p.var(ddof=1) / 4)
    t_expected = (e.mean() - p.mean()) / se
    text = compare_to_placebo(ev, pl, days=1)
    assert f"t={t_expected:+.2f}" in text
    assert "OLAY ETKISI VAR" in text
    assert f"%{(e.mean() - p.mean()) * 100:+.3f}" in text


@pytest.mark.xfail(
    strict=True,
    reason="BUG: src/analysis/event_study.py:342-343 recovers the placebo standard error as "
    "|mean/t|; when the placebo mean is exactly 0 the SE collapses to 0 although its "
    "variance is non-zero, so the Welch t is inflated",
)
def test_compare_to_placebo_zero_placebo_mean_keeps_its_variance():
    ev, pl = EventStudyResult("e", 1, 2), EventStudyResult("p", 1, 2)
    ev_vals = [0.04, 0.06, 0.05, 0.07]
    pl_vals = [0.00, 0.01, -0.01, 0.00]  # mean exactly 0, std > 0
    ev.windows = [_win([0, 0, v, 0], 1, 2) for v in ev_vals]
    pl.windows = [_win([0, 0, v, 0], 1, 2) for v in pl_vals]
    e, p = np.array(ev_vals), np.array(pl_vals)
    se = np.sqrt(e.var(ddof=1) / 4 + p.var(ddof=1) / 4)
    t_expected = (e.mean() - p.mean()) / se
    assert f"t={t_expected:+.2f}" in compare_to_placebo(ev, pl, days=1)


def test_compare_to_placebo_same_distribution_has_no_effect():
    ev, pl = EventStudyResult("e", 1, 2), EventStudyResult("p", 1, 2)
    vals = [0.01, -0.02, 0.015, -0.005, 0.0]
    ev.windows = [_win([0, 0, v, 0], 1, 2) for v in vals]
    pl.windows = [_win([0, 0, v, 0], 1, 2) for v in vals]
    text = compare_to_placebo(ev, pl, days=1)
    assert "olay etkisi YOK" in text
    assert "t=+0.00" in text.splitlines()[-1]


# --- run_event_study --------------------------------------------------------


def _filing(ticker: str, day: date, items=("2.02",)) -> Filing:
    return Filing(ticker, "0001", "8-K", day, f"acc-{ticker}-{day}", items=items)


def _setup(event_row: int = 150, extra: dict | None = None):
    """Stock = 2*bench + noise-free spike pattern around `event_row`.

    abnormal at event_row is exactly +0.05 (beta==2 is estimated before it).
    """
    b = _bench_rets()
    r = 2.0 * b
    r[event_row] += 0.05
    for k, v in (extra or {}).items():
        r[event_row + k] += v
    vol = np.full(N, 1000.0)
    vol[event_row] = 10_000.0
    return b, r, vol


def _series_oracle(r, b):
    return _oracle_abnormal(r, b, 120)


def test_run_event_study_window_matches_oracle_and_event_day_is_exact():
    b, r, vol = _setup(150, extra={1: 0.01, 2: 0.01})
    stock, bench = _frame(r, vol), _frame(b)
    cal = EventCalendar()
    ev_day = DAYS[150].date()
    cal.add(_filing("AAA", ev_day))
    res = run_event_study(cal, {"AAA": stock}, bench, pre_days=5, post_days=20)
    assert res.n == 1
    w = res.windows[0]
    oracle = _series_oracle(r, b)  # index j <-> frame row j+1
    idx = 150 - 1
    np.testing.assert_allclose(w.abnormal_returns, oracle[idx - 5 : idx + 21], atol=1e-9)
    assert len(w.abnormal_returns) == 5 + 20 + 1
    assert w.event_day_return == pytest.approx(oracle[idx])
    assert w.event_day_return == pytest.approx(0.05, abs=0.002)
    assert w.drift(2) == pytest.approx(oracle[idx + 1] + oracle[idx + 2])
    assert w.item_codes == ("2.02",)
    assert w.ticker == "AAA" and w.event_date == ev_day


def test_run_event_study_volume_ratio_includes_event_day_in_baseline():
    """CHARACTERIZATION: 20d mean volume includes the event bar itself, so the
    ratio is (10000)/((19*1000+10000)/20) = 6.897 rather than 10.0."""
    b, r, vol = _setup(150)
    cal = EventCalendar()
    cal.add(_filing("AAA", DAYS[150].date()))
    res = run_event_study(cal, {"AAA": _frame(r, vol)}, _frame(b))
    assert res.windows[0].volume_ratio == pytest.approx(10_000 / 1450.0)


def test_run_event_study_weekend_event_maps_to_next_session():
    b, r, vol = _setup(150)
    sat = DAYS[149].date() + pd.Timedelta(days=1).to_pytimedelta()  # Fri row149 + 1d = Sat
    assert sat.weekday() == 5
    cal = EventCalendar()
    cal.add(_filing("AAA", sat))
    res = run_event_study(cal, {"AAA": _frame(r, vol)}, _frame(b))
    assert res.n == 1
    oracle = _series_oracle(r, b)
    assert res.windows[0].event_day_return == pytest.approx(oracle[150 - 1])  # Monday row 150


def test_run_event_study_skips_events_outside_data_or_window():
    b, r, vol = _setup(150)
    stock, bench = _frame(r, vol), _frame(b)
    cal = EventCalendar()
    cal.add(_filing("AAA", date(2010, 1, 5)))  # long before the data
    cal.add(_filing("AAA", DAYS[2].date()))  # too early for pre_days / beta
    cal.add(_filing("AAA", DAYS[N - 5].date()))  # too late for post_days
    cal.add(_filing("AAA", date(2030, 1, 3)))  # future, beyond data
    res = run_event_study(cal, {"AAA": stock}, bench)
    assert res.n == 0


def test_run_event_study_event_exactly_at_window_edges():
    b, r, vol = _setup(150)
    stock, bench = _frame(r, vol), _frame(b)
    n_series = N - 1
    # last allowed: idx + post + 1 <= len(series)
    last_idx = n_series - 20 - 1
    first_idx = 5
    cal = EventCalendar()
    cal.add(_filing("AAA", DAYS[last_idx + 1].date()))
    cal.add(_filing("AAA", DAYS[first_idx + 1].date()))
    cal.add(_filing("AAA", DAYS[last_idx + 2].date()))  # one too late
    cal.add(_filing("AAA", DAYS[first_idx].date()))  # one too early
    res = run_event_study(cal, {"AAA": stock}, bench, pre_days=5, post_days=20)
    assert sorted(w.event_date for w in res.windows) == sorted(
        [DAYS[last_idx + 1].date(), DAYS[first_idx + 1].date()]
    )


def test_run_event_study_skips_short_frames_and_unknown_tickers():
    b, r, vol = _setup(150)
    cal = EventCalendar()
    cal.add(_filing("AAA", DAYS[150].date()))
    cal.add(_filing("BBB", DAYS[150].date()))
    data = {"AAA": _frame(r, vol).iloc[:150], "CCC": _frame(r, vol), "BBB": None}
    res = run_event_study(cal, data, _frame(b))
    assert res.n == 0


def test_run_event_study_filter_fn_and_item_codes():
    b, r, vol = _setup(150)
    cal = EventCalendar()
    day = DAYS[150].date()
    cal.add(_filing("AAA", day, items=("2.02 Results", "99.99 unknown")))
    cal.add(_filing("AAA", day, items=("5.02",)))
    all_ = run_event_study(cal, {"AAA": _frame(r, vol)}, _frame(b))
    assert all_.n == 1 and set(all_.windows[0].item_codes) == {"2.02", "5.02"}  # unknown dropped
    earn = run_event_study(
        cal, {"AAA": _frame(r, vol)}, _frame(b), filter_fn=lambda f: f.is_earnings
    )
    assert earn.windows[0].item_codes == ("2.02",)
    none = run_event_study(cal, {"AAA": _frame(r, vol)}, _frame(b), filter_fn=lambda f: False)
    assert none.n == 0


def test_run_event_study_future_prices_do_not_change_event_day_return():
    """Scramble everything after the event: t<=0 abnormal returns stay fixed."""
    b, r, vol = _setup(150)
    cal = EventCalendar()
    cal.add(_filing("AAA", DAYS[150].date()))
    base = run_event_study(cal, {"AAA": _frame(r, vol)}, _frame(b)).windows[0]
    r2, b2 = r.copy(), b.copy()
    rng = np.random.default_rng(3)
    r2[151:] = rng.normal(0.03, 0.05, N - 151)
    b2[151:] = rng.normal(-0.02, 0.04, N - 151)
    other = run_event_study(cal, {"AAA": _frame(r2, vol)}, _frame(b2)).windows[0]
    np.testing.assert_allclose(base.abnormal_returns[:6], other.abnormal_returns[:6], atol=1e-12)
    assert base.event_day_return == pytest.approx(other.event_day_return)
    assert not np.allclose(base.abnormal_returns[6:], other.abnormal_returns[6:])


# --- placebo ----------------------------------------------------------------


def _universe(n_sym: int = 3):
    b = _bench_rets()
    rng = np.random.default_rng(21)
    data = {}
    for i in range(n_sym):
        r = 1.0 * b + rng.normal(0, 0.005, N)
        r[0] = 0
        data[f"S{i}"] = _frame(r, rng.integers(500, 1500, N).astype(float))
    return data, _frame(b)


def test_placebo_is_seeded_bounded_and_well_formed():
    data, bench = _universe()
    a = run_placebo_study(data, bench, n_events_per_symbol=15, seed=5)
    b_ = run_placebo_study(data, bench, n_events_per_symbol=15, seed=5)
    c = run_placebo_study(data, bench, n_events_per_symbol=15, seed=6)
    assert a.n == 45
    assert [w.event_date for w in a.windows] == [w.event_date for w in b_.windows]
    assert [w.event_date for w in a.windows] != [w.event_date for w in c.windows]
    assert all(len(w.abnormal_returns) == 5 + 20 + 1 for w in a.windows)
    assert all(w.item_codes == () for w in a.windows)


def test_placebo_window_contents_are_real_abnormal_returns():
    data, bench = _universe(1)
    res = run_placebo_study(data, bench, n_events_per_symbol=10, seed=2)
    series = compute_abnormal_returns(data["S0"], bench)
    days = list(pd.to_datetime(series["ts"], utc=True).dt.date)
    for w in res.windows:
        idx = days.index(w.event_date)
        np.testing.assert_allclose(
            w.abnormal_returns, series["abnormal"].to_numpy()[idx - 5 : idx + 21]
        )


def test_placebo_skips_short_frames():
    data, bench = _universe(1)
    short = {"S0": data["S0"].iloc[:259]}
    assert run_placebo_study(short, bench).n == 0


# --- study_by_item ----------------------------------------------------------


def test_study_by_item_gates_on_min_events_and_sorts_by_abs_t(monkeypatch):
    monkeypatch.setattr(
        "src.analysis.event_study.ITEM_CATALOG",
        {"2.02": ("earnings", 0.8, 0.0), "5.02": ("officer", 0.5, 0.0)},
    )
    data, bench = _universe(1)
    cal = EventCalendar()
    # 4 events on 2.02 (consistent continuation) and 3 on 5.02 (noise)
    for row in (140, 150, 160, 170):
        cal.add(_filing("S0", DAYS[row].date(), items=("2.02",)))
    for row in (145, 155, 165):
        cal.add(_filing("S0", DAYS[row].date(), items=("5.02",)))
    out = study_by_item(cal, data, bench, min_events=3)
    labels = [s.label.split(" ")[0] for s in out]
    assert set(labels) == {"2.02", "5.02"}
    ts = [abs(s.signed_drift_stats(5)["t_stat"]) for s in out]
    assert ts == sorted(ts, reverse=True)
    only_big = study_by_item(cal, data, bench, min_events=4)
    assert [s.label.split(" ")[0] for s in only_big] == ["2.02"]
    assert study_by_item(cal, data, bench, min_events=30) == []
