"""Characterization tests for src/analysis/edge_lab.py.

Covers the per-trade R simulation (hand computed), EdgeReport statistics and
the viability / significance gates, the random-entry placebo, the
cross-sectional rank and surprise plumbing, and the no-lookahead contract of
`measure_edge` (bars >= t scrambled -> decisions <= t unchanged).
"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.analysis.edge_lab import (
    EdgeReport,
    TradeOutcome,
    _rank_extras,
    _simulate,
    _surprise_extras,
    build_cross_sectional_ranks,
    compare_strategies,
    compare_to_baseline,
    measure_edge,
    measure_random_baseline,
)
from src.config.schema import Regime
from src.core.types import Direction, Rationale, Signal
from src.data.fundamentals import EarningsSurprise, SurpriseBook
from src.strategies.base import Strategy

# --- helpers -------------------------------------------------------------------


def _outcome(r: float, cost: float = 0.0, regime: str = "trend", ticker: str = "A"):
    return TradeOutcome(
        ticker=ticker,
        strategy="s",
        regime=regime,
        direction="long",
        entry=100.0,
        exit=100.0,
        stop=98.0,
        bars_held=3,
        r_multiple=r,
        exit_reason="time",
        cost_r=cost,
    )


def _report(rs, cost: float = 0.0, regime: str = "trend", name: str = "s") -> EdgeReport:
    return EdgeReport(strategy=name, outcomes=[_outcome(r, cost, regime) for r in rs])


class _ZeroCost:
    def round_trip(self, **kwargs):
        return SimpleNamespace(total_usd=0.0)


def _signal(direction=Direction.LONG, entry=100.0, stop=98.0, target=106.0, trail=None):
    return Signal(
        ticker="A",
        direction=direction,
        entry_price=entry,
        stop_price=stop,
        target_price=target,
        confidence=0.5,
        strategy="t",
        strategy_version="1",
        rationale=Rationale("x", "x"),
        ts=pd.Timestamp("2024-01-02", tz="UTC").to_pydatetime(),
        regime=Regime.TREND,
        trail_atr=trail,
    )


def _sim(sig, highs, lows, closes, *, max_bars=5, atr=1.0, cost_model=None, entry_index=0, bpd=1.0):
    n = len(closes)
    decision = pd.DataFrame({"atr_14": np.full(n, atr)})
    return _simulate(
        sig,
        entry_index,
        np.asarray(highs, float),
        np.asarray(lows, float),
        np.asarray(closes, float),
        decision,
        max_bars,
        cost_model or _ZeroCost(),
        atr,
        Regime.TREND,
        bpd,
    )


# --- _simulate: hand-computed exits ---------------------------------------------


def test_simulate_target_hit_is_plus_three_r():
    out = _sim(
        _signal(),
        highs=[101, 102, 107, 108, 108, 108],
        lows=[99, 100, 101, 101, 101, 101],
        closes=[100, 101, 106, 106, 106, 106],
    )
    assert out.exit_reason == "target" and out.exit == 106.0
    assert out.bars_held == 2
    assert out.r_multiple == pytest.approx(3.0)


def test_simulate_stop_hit_is_minus_one_r():
    out = _sim(
        _signal(),
        highs=[101, 101, 101, 101, 101, 101],
        lows=[99, 97, 99, 99, 99, 99],
        closes=[100, 98, 99, 99, 99, 99],
    )
    assert out.exit_reason == "stop" and out.r_multiple == pytest.approx(-1.0)
    assert out.bars_held == 1


def test_simulate_same_bar_stop_and_target_resolves_to_stop():
    out = _sim(
        _signal(),
        highs=[101, 110, 101, 101, 101, 101],
        lows=[99, 90, 99, 99, 99, 99],
        closes=[100, 100, 100, 100, 100, 100],
    )
    assert out.exit_reason == "stop" and out.r_multiple == pytest.approx(-1.0)


def test_simulate_entry_bar_range_counts():
    """Offset 0 is the entry bar itself: its low can stop the trade out."""
    out = _sim(
        _signal(),
        highs=[101, 101, 101, 101, 101, 101],
        lows=[97, 99, 99, 99, 99, 99],
        closes=[100, 100, 100, 100, 100, 100],
    )
    assert out.exit_reason == "stop" and out.bars_held == 0


def test_simulate_time_exit_uses_close_of_last_allowed_bar():
    closes = [100, 100.5, 101, 101.5, 102, 103, 99]
    out = _sim(
        _signal(),
        highs=[c + 0.3 for c in closes],
        lows=[c - 0.3 for c in closes],
        closes=closes,
        max_bars=4,
    )
    assert out.exit_reason == "time" and out.exit == 102.0
    assert out.bars_held == 4
    assert out.r_multiple == pytest.approx((102 - 100) / 2)


def test_simulate_time_exit_when_series_ends_early():
    closes = [100, 101, 101.5]
    out = _sim(
        _signal(),
        highs=[c + 0.3 for c in closes],
        lows=[c - 0.3 for c in closes],
        closes=closes,
        max_bars=10,
    )
    assert out.exit_reason == "time" and out.exit == 101.5 and out.bars_held == 2


def test_simulate_trailing_stop_ratchets_and_never_loosens():
    # atr=1, trail=1.0: bar0 high 104 -> stop 103; bar1 high 103.5 (peak stays 104) low 102.5 hits 103
    out = _sim(
        _signal(trail=1.0),
        highs=[104, 103.5, 110, 110, 110, 110],
        lows=[99, 102.5, 100, 100, 100, 100],
        closes=[103, 103, 105, 105, 105, 105],
    )
    assert out.exit_reason == "trail" and out.exit == pytest.approx(103.0)
    assert out.r_multiple == pytest.approx(1.5)


def test_simulate_trail_uses_this_bars_extreme_only_from_next_bar():
    """The high of bar j tightens the stop for bar j+1, not for bar j itself."""
    out = _sim(
        _signal(trail=1.0, target=200.0),
        highs=[120, 101, 101, 101, 101, 101],
        lows=[99, 101, 101, 101, 101, 101],
        closes=[100, 101, 101, 101, 101, 101],
        max_bars=1,
    )
    # bar0 does not stop out although high=120 would imply stop 119 on the same bar
    assert out.bars_held == 1 and out.exit_reason == "trail" and out.exit == pytest.approx(119.0)


def test_simulate_short_target_is_plus_three_r():
    sig = _signal(Direction.SHORT, entry=100.0, stop=102.0, target=94.0)
    out = _sim(
        sig,
        highs=[101, 101, 101, 101, 101, 101],
        lows=[99, 93, 99, 99, 99, 99],
        closes=[100, 95, 99, 99, 99, 99],
    )
    assert out.exit_reason == "target" and out.r_multiple == pytest.approx(3.0)


def test_simulate_short_stop_is_minus_one_r():
    sig = _signal(Direction.SHORT, entry=100.0, stop=102.0, target=94.0)
    out = _sim(
        sig,
        highs=[101, 102.5, 101, 101, 101, 101],
        lows=[99, 99, 99, 99, 99, 99],
        closes=[100, 100, 99, 99, 99, 99],
    )
    assert out.exit_reason == "stop" and out.r_multiple == pytest.approx(-1.0)


def test_simulate_degenerate_risk_returns_none():
    zeros = [100.0] * 6

    def raw(entry, stop):  # Signal.__post_init__ already rejects these; test _simulate's own guard
        return SimpleNamespace(
            direction=Direction.LONG,
            entry_price=entry,
            stop_price=stop,
            target_price=entry + 1,
            trail_atr=None,
        )

    assert _sim(raw(100.0, 100.0), zeros, zeros, zeros) is None
    assert _sim(raw(0.0, -1.0), zeros, zeros, zeros) is None


def test_simulate_gap_through_stop_is_filled_at_stop_price():
    """CHARACTERIZATION (optimistic bias): `_simulate` receives no open prices,
    so a bar that gaps far below the stop is still booked at exactly -1R.
    """
    out = _sim(
        _signal(),
        highs=[101, 91, 91, 91, 91, 91],
        lows=[99, 90, 90, 90, 90, 90],
        closes=[100, 90.5, 90.5, 90.5, 90.5, 90.5],
    )
    assert out.exit == 98.0 and out.r_multiple == pytest.approx(-1.0)


def test_simulate_cost_is_converted_to_r_with_real_cost_model(config):
    from src.cost.model import CostModel

    model = CostModel(config.cost)
    closes = [100, 100.2, 100.1, 100.0, 100.0, 100.0]
    kwargs = dict(
        highs=[c + 0.3 for c in closes],
        lows=[c - 0.3 for c in closes],
        closes=closes,
        max_bars=3,
        cost_model=model,
    )
    out = _sim(_signal(), **kwargs)
    assert out.cost_r > 0
    manual = model.round_trip(
        notional=1.0, price=100.0, direction=Direction.LONG, atr=1.0, holding_days=out.bars_held
    ).total_usd / (2.0 / 100.0)
    assert out.cost_r == pytest.approx(manual)
    assert out.net_r == pytest.approx(out.r_multiple - out.cost_r)


def test_simulate_holding_days_scale_with_bars_per_day():
    class Recorder:
        def __init__(self):
            self.holding_days = []

        def round_trip(self, **kwargs):
            self.holding_days.append(kwargs["holding_days"])
            return SimpleNamespace(total_usd=0.0)

    closes = [100.0] * 8
    base = dict(highs=[100.3] * 8, lows=[99.7] * 8, closes=closes, max_bars=6)
    for bpd in (1.0, 26.0):
        rec = Recorder()
        out = _sim(_signal(), bpd=bpd, cost_model=rec, **base)
        assert out.bars_held == 6
        assert rec.holding_days == [pytest.approx(6 / bpd)]


# --- EdgeReport: statistics and gates --------------------------------------------


def test_report_statistics_hand_computed():
    rep = _report([3, -1, -1, 2], cost=0.1)
    assert rep.n == 4
    np.testing.assert_allclose(rep.r_values, [2.9, -1.1, -1.1, 1.9])
    assert rep.expectancy_r == pytest.approx(0.65)
    assert rep.win_rate == 0.5
    assert rep.avg_win_r == pytest.approx(2.4)
    assert rep.avg_loss_r == pytest.approx(1.1)
    assert rep.reward_risk == pytest.approx(2.4 / 1.1)
    assert rep.profit_factor == pytest.approx(4.8 / 2.2)
    assert rep.best_r == pytest.approx(2.9)


def test_cost_can_turn_a_gross_win_into_a_net_loss():
    o = _outcome(0.05, cost=0.1)
    assert o.net_r == pytest.approx(-0.05) and not o.is_win
    assert _outcome(0.1, cost=0.1).is_win is False  # exactly break-even is not a win


def test_empty_report_is_all_zero_and_not_viable():
    rep = EdgeReport("none")
    assert (rep.n, rep.expectancy_r, rep.win_rate, rep.profit_factor, rep.best_r) == (
        0,
        0.0,
        0.0,
        0.0,
        0.0,
    )
    assert rep.reward_risk == 0.0 and rep.tail_contribution == 0.0 and not rep.is_viable
    assert "hic sinyal" in rep.render()


def test_profit_factor_sentinels():
    assert _report([1, 2]).profit_factor == 999.0  # no losses
    assert _report([-1, -2]).profit_factor == 0.0  # no wins


def test_viability_requires_30_trades_and_positive_expectancy():
    assert _report([0.5] * 30).is_viable
    assert not _report([0.5] * 29).is_viable  # sample-size gate
    assert not _report([0.5] * 15 + [-0.5] * 15).is_viable  # expectancy == 0
    assert not _report([1.0] * 10 + [-0.5] * 20 + [0.1] * 0).is_viable  # negative expectancy


def test_viability_has_no_significance_test():
    """CHARACTERIZATION: n>=30 and mean>0 is the whole gate. A report whose
    mean is statistically indistinguishable from 0 (t~0.14) is 'YASIYOR'."""
    rs = [2.0] * 15 + [-1.9] * 15 + [0.01]  # mean ~0.0016, sd ~2
    rep = _report(rs)
    t = rep.expectancy_r / (rep.r_values.std(ddof=1) / np.sqrt(rep.n))
    assert abs(t) < 0.2
    assert rep.is_viable
    assert "YASIYOR" in rep.render()


def test_tail_contribution_needs_ten_wins_and_is_hand_computed():
    assert _report([1.0] * 9 + [-1.0] * 5).tail_contribution == 0.0
    rep = _report([float(k) for k in range(1, 11)])  # wins 1..10
    # 90th percentile = 9.1 -> only the "10" qualifies -> 10 / 55
    assert rep.tail_contribution == pytest.approx(10 / 55)


def test_by_regime_hand_computed():
    rep = EdgeReport(
        "s",
        [
            _outcome(2.0, regime="trend"),
            _outcome(-1.0, regime="trend"),
            _outcome(-1.0, regime="range"),
            _outcome(-0.5, regime="range"),
        ],
    )
    br = rep.by_regime()
    assert br["trend"] == {"n": 2, "expectancy_r": 0.5, "win_rate": 0.5, "profit_factor": 2.0}
    assert br["range"]["profit_factor"] == 0.0  # losses only
    assert br["range"]["n"] == 2 and br["range"]["expectancy_r"] == pytest.approx(-0.75)
    assert br["range"]["win_rate"] == 0.0


def test_render_verdict_and_regime_section():
    good = EdgeReport(
        "g", [_outcome(0.4, regime="trend")] * 20 + [_outcome(0.3, regime="range")] * 15
    )
    text = good.render()
    assert "YASIYOR" in text and "Rejim kirilimi" in text and "35 islem" in text
    assert "OLU" in _report([-0.5] * 40).render()
    assert "Rejim kirilimi" not in _report([0.5] * 31).render()


def test_compare_to_baseline_t_stat_and_verdict_hand_computed():
    s = _report([1.0, 2.0, 3.0, 2.0, 1.5], name="strat")
    b = _report([0.0, 0.5, -0.5, 0.2, -0.2], name="base")
    se = np.sqrt(s.r_values.var(ddof=1) / 5 + b.r_values.var(ddof=1) / 5)
    t = (s.expectancy_r - b.expectancy_r) / se
    text = compare_to_baseline(s, b)
    assert f"t={t:+.2f}" in text and "GERCEK EDGE" in text
    flat = compare_to_baseline(b, b)
    assert "edge YOK" in flat and "t=+0.00" in flat


def test_compare_to_baseline_requires_more_than_two_t_sigma():
    s = _report([0.5, -0.4, 0.6, -0.3, 0.55, -0.35])
    b = _report([0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    text = compare_to_baseline(s, b)
    t = float(text.split("t=")[1].split()[0])
    assert (t > 2.0) == ("GERCEK EDGE" in text)


def test_compare_strategies_sorts_by_expectancy_and_labels_viability():
    reports = [
        _report([0.1] * 31, name="mid"),
        _report([0.9] * 31, name="best"),
        _report([-0.2] * 5, name="bad"),
    ]
    lines = compare_strategies(reports).splitlines()
    names = [
        ln.split()[0] for ln in lines if ln.split() and ln.split()[0] in {"mid", "best", "bad"}
    ]
    assert names == ["best", "mid", "bad"]
    assert "YASIYOR" in [ln for ln in lines if ln.startswith("best")][0]
    assert "OLU" in [ln for ln in lines if ln.startswith("bad")][0]


# --- measure_edge with a stub strategy -------------------------------------------


def _frame(n: int = 90, seed: int = 0, drift: float = 0.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.01, n)))
    open_ = close * (1 + rng.normal(0, 0.002, n))
    spread = np.abs(rng.normal(0.004, 0.001, n)) * close
    return pd.DataFrame(
        {
            "ts": pd.date_range("2023-01-02", periods=n, freq="B"),
            "open": open_,
            "high": np.maximum(open_, close) + spread,
            "low": np.minimum(open_, close) - spread,
            "close": close,
            "volume": rng.integers(1_000, 5_000, n).astype(float),
        }
    )


class Probe(Strategy):
    """Signals on a chosen set of timestamps (or every bar) and records contexts."""

    name = "probe"

    def __init__(self, at=None, stop_atr=3.0, target_atr=60.0):
        super().__init__()
        self.at, self.stop_atr, self.target_atr = at, stop_atr, target_atr
        self.seen: list = []

    def evaluate(self, ctx):
        self.seen.append(ctx)
        if self.at is not None and ctx.ts.replace(tzinfo=None) not in self.at:
            return None
        atr = ctx.feature("atr_14")
        entry = ctx.reference_price
        return Signal(
            ticker=ctx.ticker,
            direction=Direction.LONG,
            entry_price=entry,
            stop_price=entry - self.stop_atr * atr,
            target_price=entry + self.target_atr * atr,
            confidence=0.5,
            strategy="probe",
            strategy_version="1",
            rationale=Rationale("p", "p"),
            ts=ctx.ts,
            regime=ctx.regime,
        )

    def active_regimes(self):
        return set(Regime)

    def version(self):
        return "1"


def test_measure_edge_skips_short_frames_and_counts_symbols(config):
    rep = measure_edge(Probe(), {"S": _frame(40), "N": None}, config.cost, warmup=30)
    assert rep.symbols_scanned == 0 and rep.n == 0
    rep = measure_edge(Probe(at=set()), {"L": _frame(60)}, config.cost, warmup=30)
    assert rep.symbols_scanned == 1 and rep.signals_generated == 0


def test_measure_edge_one_position_per_symbol_blocks_overlap(config):
    frame = _frame(90, seed=1)
    probe = Probe(stop_atr=30.0)  # never stopped out -> every trade is a max_bars time exit
    rep = measure_edge(probe, {"A": frame}, config.cost, max_bars=5, warmup=30)
    # each trade occupies bars i..i+5 and blocks until i+6
    expected = len(range(30, len(frame) - 1, 6))
    assert rep.n == expected
    assert {o.bars_held for o in rep.outcomes} == {5}
    free = measure_edge(
        Probe(stop_atr=30.0),
        {"A": frame},
        config.cost,
        max_bars=5,
        warmup=30,
        one_position_per_symbol=False,
    )
    assert free.n == len(frame) - 1 - 30


def test_measure_edge_entry_is_bar_open_and_decision_row_is_prior_bar_only(config):
    frame = _frame(90, seed=2)
    probe = Probe(at=set())
    measure_edge(probe, {"A": frame}, config.cost, warmup=30)
    ctx = probe.seen[0]
    i = 30
    assert ctx.reference_price == pytest.approx(frame["open"].iloc[i])
    # decision features at i are those of bar i-1 (shifted), not bar i
    assert ctx.decision["prev_close"] == pytest.approx(frame["close"].iloc[i - 1])
    assert ctx.decision["prev_close"] != pytest.approx(frame["close"].iloc[i])
    assert len(probe.seen) == len(frame) - 1 - 30


def _scramble_from(frame: pd.DataFrame, t: int, seed: int = 5) -> pd.DataFrame:
    out = frame.copy()
    rng = np.random.default_rng(seed)
    n = len(frame) - t
    close = 40 * np.exp(np.cumsum(rng.normal(0.03, 0.08, n)))
    out.loc[t:, "close"] = close
    out.loc[t:, "open"] = close * 1.03
    out.loc[t:, "high"] = close * 1.2
    out.loc[t:, "low"] = close * 0.8
    out.loc[t:, "volume"] = rng.integers(10, 99_999, n).astype(float)
    return out


def test_measure_edge_decisions_up_to_t_ignore_bars_from_t(config):
    """Scramble bars >= t (high/low/close/volume; open of t is knowable at t).
    Every decision-frame feature seen at i <= t must be unchanged."""
    frame = _frame(100, seed=3)
    t = 70
    a, b = Probe(at=set()), Probe(at=set())
    measure_edge(a, {"A": frame}, config.cost, warmup=30)
    measure_edge(b, {"A": _scramble_from(frame, t)}, config.cost, warmup=30)
    assert len(a.seen) == len(b.seen)
    after_differs = False
    for i, (ca, cb) in enumerate(zip(a.seen, b.seen, strict=True), start=30):
        if i > t:
            # control: the scramble is real, so features after t do change
            after_differs |= (
                not ca.decision.drop(["ts", "open"])
                .astype(float)
                .equals(cb.decision.drop(["ts", "open"]).astype(float))
            )
            continue
        da = ca.decision.drop(["ts", "open"]).astype(float)
        db = cb.decision.drop(["ts", "open"]).astype(float)
        pd.testing.assert_series_equal(da, db, check_names=False)
        assert ca.regime == cb.regime
    assert after_differs


def test_measure_edge_trade_outcomes_before_t_do_not_depend_on_future_for_entry(config):
    """A trade whose signal fired before t and exits before t is unchanged."""
    frame = _frame(100, seed=4)
    t = 80
    at = {frame["ts"].iloc[40].to_pydatetime()}
    base = measure_edge(
        Probe(at=at, stop_atr=1.0, target_atr=1.0),
        {"A": frame},
        config.cost,
        max_bars=10,
        warmup=30,
    )
    other = measure_edge(
        Probe(at=at, stop_atr=1.0, target_atr=1.0),
        {"A": _scramble_from(frame, t)},
        config.cost,
        max_bars=10,
        warmup=30,
    )
    assert base.n == other.n == 1
    assert base.outcomes[0].exit_reason in {"stop", "target"} and base.outcomes[0].bars_held < 10
    assert base.outcomes[0] == other.outcomes[0]


# --- cross-sectional ranks -------------------------------------------------------


def _rank_data(n=90):
    up, down = _frame(n, seed=7, drift=0.01), _frame(n, seed=8, drift=-0.01)
    for f in (up, down):
        f["ts"] = pd.date_range("2023-01-02", periods=n, freq="B", tz="UTC")
    return {"UP": up, "DOWN": down}


def test_cross_sectional_rank_orders_by_prior_momentum():
    data = _rank_data()
    ranks = build_cross_sectional_ranks(data)
    ts = data["UP"]["ts"].iloc[80]
    assert ranks["UP"][ts] == 1 and ranks["DOWN"][ts] == 2


def test_cross_sectional_rank_skips_short_frames_and_warmup_nans():
    data = _rank_data()
    data["TINY"] = data["UP"].iloc[:40]
    ranks = build_cross_sectional_ranks(data)
    assert "TINY" not in ranks
    first_ts = data["UP"]["ts"].iloc[0]
    assert first_ts not in ranks["UP"]  # ret_20 is NaN during warmup


def test_cross_sectional_rank_at_t_ignores_bars_from_t():
    data = _rank_data()
    t = 70
    base = build_cross_sectional_ranks(data)
    flipped = {
        "UP": _scramble_from(data["UP"], t).assign(ts=data["UP"]["ts"]),
        "DOWN": data["DOWN"],
    }
    other = build_cross_sectional_ranks(flipped)
    ts_t = data["UP"]["ts"].iloc[t]
    assert other["UP"][ts_t] == base["UP"][ts_t]
    assert other["DOWN"][ts_t] == base["DOWN"][ts_t]


def test_rank_extras_variants():
    ts = pd.Timestamp("2024-03-04", tz="UTC")
    ranks = {"A": {ts: 3}}
    assert _rank_extras(None, "A", ts, 10) == {"momentum_universe_size": 10}
    assert _rank_extras(ranks, "A", ts, 10) == {"momentum_rank": 3, "momentum_universe_size": 10}
    assert _rank_extras(ranks, "A", ts.tz_localize(None), 10)["momentum_rank"] == 3  # naive -> UTC
    assert "momentum_rank" not in _rank_extras(ranks, "A", ts + pd.Timedelta(days=1), 10)
    assert "momentum_rank" not in _rank_extras(ranks, "B", ts, 10)


# --- surprise plumbing -----------------------------------------------------------


def _surprise(filed: date, sue: float = 2.0) -> EarningsSurprise:
    return EarningsSurprise(
        ticker="A",
        fiscal_year=2024,
        fiscal_period="Q1",
        period_end=filed - timedelta(days=40),
        filed=filed,
        eps=1.0,
        eps_year_ago=0.5,
        surprise=0.5,
        sue=sue,
        history_size=8,
    )


def test_surprise_extras_without_book_is_empty():
    assert _surprise_extras(None, "A", np.datetime64("2024-05-10")) == {}


def test_surprise_extras_days_since_filing_window():
    book = SurpriseBook()
    book.add_many([_surprise(date(2024, 5, 10), sue=2.5)])
    for lag, expected in ((1, 1), (3, 3)):
        day = np.datetime64(date(2024, 5, 10) + timedelta(days=lag))
        assert _surprise_extras(book, "A", day) == {"sue": 2.5, "days_since_filing": expected}
    assert _surprise_extras(book, "A", np.datetime64(date(2024, 5, 14))) == {}  # 4 days: stale
    assert _surprise_extras(book, "B", np.datetime64(date(2024, 5, 10))) == {}


def test_surprise_extras_never_shows_a_filing_dated_after_the_bar():
    book = SurpriseBook()
    book.add_many([_surprise(date(2024, 5, 10))])
    assert _surprise_extras(book, "A", np.datetime64(date(2024, 5, 9))) == {}
    assert _surprise_extras(book, "A", np.datetime64(date(2024, 5, 8))) == {}


@pytest.mark.xfail(
    strict=True,
    reason="BUG/RISK: src/analysis/edge_lab.py:425 (`range(0, 4)`) exposes a filing dated D to "
    "the strategy at bar D's open (days_since_filing=0; earnings_drift.py:188 accepts 0) "
    "although the SEC date has no time of day; an after-close filing makes the entry at D's "
    "open trade on information that was not yet public",
)
def test_surprise_not_exposed_on_its_own_filing_date_bar_open():
    book = SurpriseBook()
    book.add_many([_surprise(date(2024, 5, 10))])
    extras = _surprise_extras(book, "A", np.datetime64("2024-05-10T00:00"))
    assert extras.get("days_since_filing", 1) >= 1


# --- random-entry placebo ----------------------------------------------------------


def test_random_baseline_seeded_bounded_and_long_only(config):
    data = {"A": _frame(100, seed=11), "B": _frame(100, seed=12), "short": _frame(40)}
    kw = dict(max_bars=10, warmup=30, entries_per_symbol=8)
    a = measure_random_baseline(data, config.cost, seed=1, **kw)
    b = measure_random_baseline(data, config.cost, seed=1, **kw)
    c = measure_random_baseline(data, config.cost, seed=2, **kw)
    assert a.symbols_scanned == 2
    assert 0 < a.n <= 16
    assert [o.entry for o in a.outcomes] == [o.entry for o in b.outcomes]
    assert [o.entry for o in a.outcomes] != [o.entry for o in c.outcomes]
    assert all(o.direction == "long" and o.stop < o.entry for o in a.outcomes)
    opens = {
        round(float(x), 9) for f in ("A", "B") for x in data[f]["open"].iloc[30 : 100 - 10 - 2]
    }
    assert {round(o.entry, 9) for o in a.outcomes} <= opens
    assert a.strategy.startswith("RASTGELE")


def test_random_baseline_entries_exclude_the_final_bars(config):
    data = {"A": _frame(60, seed=13)}
    rep = measure_random_baseline(data, config.cost, max_bars=10, warmup=30, entries_per_symbol=50)
    last_allowed = {round(float(x), 9) for x in data["A"]["open"].iloc[30 : 60 - 10 - 2]}
    assert rep.n > 0 and {round(o.entry, 9) for o in rep.outcomes} <= last_allowed
    assert measure_random_baseline(data, config.cost, max_bars=40, warmup=30).n == 0
