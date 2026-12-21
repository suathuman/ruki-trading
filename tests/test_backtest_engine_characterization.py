"""Characterization tests for src/backtest/engine.py.

These pin CURRENT behavior on tiny synthetic OHLC frames so strategy
decisions driven by backtest output cannot silently drift. A scripted
strategy emits signals at chosen timestamps; bar highs/lows are hand-set to
trigger stops, targets and time exits deterministically.
"""

from __future__ import annotations

import logging
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from src.backtest.engine import (
    BacktestConfig,
    BacktestEngine,
    BacktestPosition,
    BacktestResult,
)
from src.backtest.metrics import TradeRecord, compute_metrics
from src.config.schema import Regime
from src.core.types import Direction, Rationale, Signal
from src.data.calendar import MarketCalendar
from src.strategies.base import Strategy

WARMUP = 30
ENTRY = 40  # bar index where the scripted signal fires


class Scripted(Strategy):
    """Emit a fixed-offset signal at given timestamps (entry = bar open)."""

    def __init__(self, plan: dict, name: str = "trend_breakout") -> None:
        super().__init__()
        self.name = name
        self.plan = plan
        self.seen: dict = {}

    def evaluate(self, ctx):
        self.seen[ctx.ts] = ctx.decision
        p = self.plan.get(ctx.ts)
        if p is None:
            return None
        direction = p.get("dir", Direction.LONG)
        sg = direction.sign
        e = ctx.reference_price
        return Signal(
            ticker=ctx.ticker,
            direction=direction,
            entry_price=e,
            stop_price=e - sg * p["stop"],
            target_price=e + sg * p["target"],
            confidence=p.get("conf", 0.7),
            strategy=self.name,
            strategy_version="1",
            rationale=Rationale("a", "b"),
            ts=ctx.ts,
            regime=ctx.regime,
            max_holding_days=p.get("hold", 10.0),
            trail_atr=p.get("trail"),
        )

    def active_regimes(self):
        return set(Regime)

    def version(self):
        return "1"


class Boom(Strategy):
    name = "trend_breakout"

    def evaluate(self, ctx):
        raise RuntimeError("strategy exploded")

    def active_regimes(self):
        return set(Regime)

    def version(self):
        return "1"


def make_frame(n: int = 60, start: str = "2025-01-02", base: float = 100.0, seed: int = 1):
    ts = pd.bdate_range(start, periods=n, tz="UTC")
    rng = np.random.default_rng(seed)
    c = base + np.cumsum(rng.normal(0, 0.3, n))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) + 0.5
    lo = np.minimum(o, c) - 0.5
    return pd.DataFrame(
        {"ts": ts, "open": o, "high": h, "low": lo, "close": c, "volume": np.full(n, 5e6)}
    )


def at(df, i):
    return df.ts[i].to_pydatetime()


def make_engine(config, calendar, plan, solo=True, **bt):
    bt.setdefault("warmup_bars", WARMUP)
    strat = Scripted(plan)
    eng = BacktestEngine(config, [strat], calendar, BacktestConfig(solo_mode=solo, **bt))
    return eng, strat


def run_one(config, calendar, df, plan, **bt):
    eng, strat = make_engine(config, calendar, plan, **bt)
    return eng.run({"AAPL": df}), eng, strat


# --------------------------------------------------------------------------
# exits
# --------------------------------------------------------------------------


def test_target_hit_fills_at_target_and_pnl_identity(config, calendar):
    df = make_frame()
    df.loc[ENTRY + 2, "high"] = df.loc[ENTRY, "open"] + 7
    res, _, _ = run_one(config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t.exit_reason == "target"
    assert t.exit_price == pytest.approx(df.loc[ENTRY, "open"] + 6.0)
    assert t.opened_at == df.ts[ENTRY]
    assert t.closed_at == df.ts[ENTRY + 2]
    # pnl = gross - all costs
    gross = (t.exit_price - t.entry_price) * t.size
    assert t.pnl_usd == pytest.approx(gross - t.cost_usd)
    assert t.cost_usd >= t.spread_usd > 0
    assert t.confidence == 0.7
    assert t.strategy == "trend_breakout" and t.direction == "long"
    assert res.metrics.final_equity == pytest.approx(config.capital.initial_equity_usd + t.pnl_usd)


def test_stop_hit_fills_at_stop_and_loses(config, calendar):
    df = make_frame()
    df.loc[ENTRY + 3, "low"] = df.loc[ENTRY, "open"] - 4
    res, _, _ = run_one(config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    t = res.trades[0]
    assert t.exit_reason == "stop"
    assert t.exit_price == pytest.approx(df.loc[ENTRY, "open"] - 3.0)
    assert t.pnl_usd < 0
    assert res.metrics.profit_factor == 0.0
    assert res.metrics.longest_losing_streak == 1


def test_same_bar_stop_and_target_stop_wins(config, calendar):
    """Pessimistic assumption: both touched in one bar -> STOP first."""
    df = make_frame()
    o = df.loc[ENTRY, "open"]
    df.loc[ENTRY + 2, "high"] = o + 7
    df.loc[ENTRY + 2, "low"] = o - 4
    res, _, _ = run_one(config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    assert res.trades[0].exit_reason == "stop"


def test_short_target_and_stop(config, calendar):
    df = make_frame()
    o = df.loc[ENTRY, "open"]
    df.loc[ENTRY + 2, "low"] = o - 7
    res, _, _ = run_one(
        config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0, dir=Direction.SHORT)}
    )
    t = res.trades[0]
    assert (t.direction, t.exit_reason) == ("short", "target")
    assert t.exit_price == pytest.approx(o - 6.0)
    assert t.pnl_usd > 0 or t.cost_usd > 0  # gross positive, costs may eat part

    df2 = make_frame()
    df2.loc[ENTRY + 2, "high"] = o + 4
    res2, _, _ = run_one(
        config, calendar, df2, {at(df2, ENTRY): dict(stop=3.0, target=6.0, dir=Direction.SHORT)}
    )
    assert res2.trades[0].exit_reason == "stop"
    assert res2.trades[0].pnl_usd < 0


def test_gap_through_stop_still_fills_at_stop_price(config, calendar):
    """Characterization: no gap modelling; fill is the stop level even if the
    bar opened (and traded entirely) far below it."""
    df = make_frame()
    o = df.loc[ENTRY, "open"]
    for col, v in (("open", o - 20), ("high", o - 19), ("low", o - 21), ("close", o - 20)):
        df.loc[ENTRY + 2, col] = v
    res, _, _ = run_one(config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    t = res.trades[0]
    assert t.exit_reason == "stop"
    assert t.exit_price == pytest.approx(o - 3.0)


def test_stop_touched_on_entry_bar_is_honoured(config, calendar):
    df = make_frame()
    o = df.loc[ENTRY, "open"]
    df.loc[ENTRY, "low"] = o - 10  # entry bar trades far below the stop
    res, _, _ = run_one(config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    t = res.trades[0]
    assert t.exit_reason == "stop"
    assert t.closed_at == df.ts[ENTRY]


def test_target_touched_on_entry_bar_is_honoured_and_stop_wins_ties(config, calendar):
    df = make_frame()
    o = df.loc[ENTRY, "open"]
    df.loc[ENTRY, "high"] = o + 10  # only the target is inside the entry bar's range
    res, _, _ = run_one(config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    t = res.trades[0]
    assert (t.exit_reason, t.closed_at) == ("target", df.ts[ENTRY])
    assert t.exit_price == pytest.approx(o + 6.0)

    df2 = make_frame()
    df2.loc[ENTRY, "high"] = o + 10
    df2.loc[ENTRY, "low"] = o - 10  # both inside the same bar -> worst case: stop
    res2, _, _ = run_one(config, calendar, df2, {at(df2, ENTRY): dict(stop=3.0, target=6.0)})
    assert res2.trades[0].exit_reason == "stop"
    assert res2.trades[0].closed_at == df2.ts[ENTRY]


def test_time_exit_uses_signal_window_and_bar_close(config, calendar):
    df = make_frame()
    res, _, _ = run_one(
        config, calendar, df, {at(df, ENTRY): dict(stop=30.0, target=60.0, hold=3.0)}
    )
    t = res.trades[0]
    assert t.exit_reason == "time"
    # holding is measured in CALENDAR days: Thu entry -> Mon bar is 4 days >= 3
    assert t.holding_days == 4.0
    assert t.closed_at == df.ts[ENTRY + 2]
    assert t.exit_price == pytest.approx(df.loc[ENTRY + 2, "close"])


def test_engine_max_holding_days_caps_longer_signal_window(config, calendar):
    df = make_frame()
    res, _, _ = run_one(
        config,
        calendar,
        df,
        {at(df, ENTRY): dict(stop=30.0, target=60.0, hold=100.0)},
        max_holding_days=2.0,
    )
    t = res.trades[0]
    assert t.exit_reason == "time"
    assert t.closed_at == df.ts[ENTRY + 2]


def test_open_position_force_closed_at_last_bar(config, calendar):
    df = make_frame(n=45)  # timeline ends 5 bars after entry
    res, _, _ = run_one(
        config,
        calendar,
        df,
        {at(df, 40): dict(stop=30.0, target=60.0, hold=999.0)},
        max_holding_days=999,
    )
    t = res.trades[0]
    assert t.exit_reason == "time"
    assert t.closed_at == df.ts[44]
    assert t.exit_price == pytest.approx(df.loc[44, "close"])
    # extra equity point appended for the forced close
    assert len(res.equity_curve) == len(res.timestamps) + 1
    assert res.equity_curve[-1] == pytest.approx(res.metrics.final_equity)


def test_trailing_stop_ratchets_up_never_down():
    sig = Signal(
        ticker="X",
        direction=Direction.LONG,
        entry_price=100,
        stop_price=97,
        target_price=200,
        confidence=0.7,
        strategy="s",
        strategy_version="1",
        rationale=Rationale("a", "b"),
        ts=pd.Timestamp("2025-01-02", tz="UTC"),
        regime=Regime.TREND,
        trail_atr=2.0,
    )
    pos = BacktestPosition(sig, 1.0, 100.0, sig.ts, 97.0, 200.0, None, 0.0, 0.0, peak_price=100.0)
    pos.update_trail(high=110, low=105, atr=2.0)
    assert pos.stop == pytest.approx(106.0)  # 110 - 2*2
    pos.update_trail(high=108, low=90, atr=2.0)  # pullback: stop must NOT retreat
    assert pos.stop == pytest.approx(106.0)
    assert pos.peak_price == 110
    pos.update_trail(high=120, low=115, atr=0.0)  # atr<=0 -> no-op
    assert pos.stop == pytest.approx(106.0)


def test_trailing_stop_short_ratchets_down_and_noop_without_trail():
    base = dict(
        ticker="X",
        direction=Direction.SHORT,
        entry_price=100,
        stop_price=103,
        target_price=1,
        confidence=0.7,
        strategy="s",
        strategy_version="1",
        rationale=Rationale("a", "b"),
        ts=pd.Timestamp("2025-01-02", tz="UTC"),
        regime=Regime.TREND,
    )
    pos = BacktestPosition(
        Signal(**base, trail_atr=1.0), 1.0, 100.0, base["ts"], 103.0, 1.0, None, 0.0, 0.0, 100.0
    )
    pos.update_trail(high=99, low=90, atr=2.0)
    assert pos.stop == pytest.approx(92.0)  # 90 + 1*2
    pos.update_trail(high=99, low=95, atr=2.0)
    assert pos.stop == pytest.approx(92.0)
    nt = BacktestPosition(Signal(**base), 1.0, 100.0, base["ts"], 103.0, 1.0, None, 0.0, 0.0, 100.0)
    nt.update_trail(high=99, low=50, atr=2.0)
    assert nt.stop == 103.0


def test_position_notional_and_unrealized():
    sig = Signal(
        ticker="X",
        direction=Direction.SHORT,
        entry_price=50,
        stop_price=55,
        target_price=40,
        confidence=0.7,
        strategy="s",
        strategy_version="1",
        rationale=Rationale("a", "b"),
        ts=pd.Timestamp("2025-01-02", tz="UTC"),
        regime=Regime.TREND,
    )
    pos = BacktestPosition(sig, 4.0, 50.0, sig.ts, 55.0, 40.0, None, 0.0, 0.0)
    assert pos.notional == 200.0
    assert pos.unrealized(45.0) == pytest.approx(20.0)
    assert pos.unrealized(55.0) == pytest.approx(-20.0)


# --------------------------------------------------------------------------
# fills and costs
# --------------------------------------------------------------------------


def test_entry_fill_is_open_plus_slippage_for_long_minus_for_short(config, calendar):
    df = make_frame()
    o = df.loc[ENTRY, "open"]
    long_res, _, _ = run_one(config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    short_res, _, _ = run_one(
        config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0, dir=Direction.SHORT)}
    )
    assert long_res.trades[0].entry_price > o
    assert short_res.trades[0].entry_price < o
    zero, _, _ = run_one(
        config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0)}, slippage_atr_fraction=0.0
    )
    assert zero.trades[0].entry_price == pytest.approx(o)


def test_more_slippage_means_worse_pnl(config, calendar):
    df = make_frame()
    df.loc[ENTRY + 2, "high"] = df.loc[ENTRY, "open"] + 7
    plan = {at(df, ENTRY): dict(stop=3.0, target=6.0)}
    lo, _, _ = run_one(config, calendar, df, plan, slippage_atr_fraction=0.0)
    hi, _, _ = run_one(config, calendar, df, plan, slippage_atr_fraction=0.5)
    assert hi.trades[0].entry_price > lo.trades[0].entry_price
    assert hi.trades[0].pnl_usd < lo.trades[0].pnl_usd


def test_slippage_past_stop_voids_the_trade(config, calendar):
    """Fill beyond the stop -> _open returns None: no position, no trade."""
    df = make_frame()
    res, _, _ = run_one(
        config,
        calendar,
        df,
        {at(df, ENTRY): dict(stop=0.001, target=6.0)},
        slippage_atr_fraction=5.0,
    )
    assert res.trades == []
    assert res.signals_generated == 1


def test_financing_grows_with_holding_time(config, calendar):
    df = make_frame()
    short_hold, _, _ = run_one(
        config, calendar, df, {at(df, ENTRY): dict(stop=30.0, target=60.0, hold=1.0)}
    )
    long_hold, _, _ = run_one(
        config, calendar, df, {at(df, ENTRY): dict(stop=30.0, target=60.0, hold=10.0)}
    )
    a, b = short_hold.trades[0], long_hold.trades[0]
    assert b.holding_days > a.holding_days
    # entry cost is size-dependent only; extra cost must come from carry (>=)
    assert b.cost_usd >= a.cost_usd


def test_cost_filter_rejects_tiny_edge(config, calendar):
    df = make_frame()
    res, _, _ = run_one(config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=0.05)})
    assert res.signals_generated == 1
    assert res.signals_rejected_cost == 1
    assert res.trades == []


# --------------------------------------------------------------------------
# risk gating / kill switch / abstention
# --------------------------------------------------------------------------


def test_kill_switch_engaged_blocks_all_entries(config, calendar):
    df = make_frame()
    eng, _ = make_engine(config, calendar, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    eng.kill.manual("test")
    res = eng.run({"AAPL": df})
    assert res.trades == []
    assert res.signals_rejected_risk == 1
    assert res.rejection_breakdown == {"killswitch": 1}


def test_pause_blocks_entries_with_paused_code(config, calendar):
    df = make_frame()
    eng, _ = make_engine(config, calendar, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    eng.kill.pause()
    res = eng.run({"AAPL": df})
    assert res.trades == []
    assert res.rejection_breakdown == {"paused": 1}


def test_kill_switch_does_not_liquidate_open_position(config, calendar):
    """Engaging the kill switch mid-run only blocks NEW entries; the engine's
    exit loop still manages the open position (stop/target/time)."""
    df = make_frame()
    df.loc[ENTRY + 2, "high"] = df.loc[ENTRY, "open"] + 7
    plan = {
        at(df, ENTRY): dict(stop=3.0, target=6.0),
        at(df, ENTRY + 1): dict(stop=3.0, target=6.0),
    }
    eng, strat = make_engine(config, calendar, plan)
    orig = strat.evaluate

    def hook(ctx):
        if ctx.ts == df.ts[ENTRY + 1]:
            eng.kill.manual("mid-run")
        return orig(ctx)

    strat.evaluate = hook
    res = eng.run({"AAPL": df})
    assert [t.exit_reason for t in res.trades] == ["target"]


def test_daily_loss_limit_blocks_same_day_reentry_after_stop_out(config, calendar):
    df = make_frame()
    df.loc[ENTRY + 1, "low"] = df.loc[ENTRY, "open"] - 4  # stop out on bar ENTRY+1
    plan = {
        at(df, ENTRY): dict(stop=3.0, target=6.0),
        at(df, ENTRY + 1): dict(stop=3.0, target=6.0),
    }
    free, _, _ = run_one(config, calendar, df, plan)
    assert free.trades[0].exit_reason == "stop"
    assert free.signals_generated == 2  # re-entry on the stop-out bar allowed
    loss_pct = -free.trades[0].pnl_usd / config.capital.initial_equity_usd
    assert loss_pct < config.risk.max_daily_loss_pct

    tight = config.model_copy(
        update={"risk": config.risk.model_copy(update={"max_daily_loss_pct": loss_pct / 2})}
    )
    gated, _, _ = run_one(tight, calendar, df, plan)
    assert gated.trades[0].exit_reason == "stop"
    # whole evaluation is skipped for the day: the 2nd signal is never even generated
    assert gated.signals_generated == 1
    assert len(gated.trades) == 1


def test_zero_weekly_trade_budget_skips_evaluation_entirely(config, calendar):
    df = make_frame()
    cfg = config.model_copy(
        update={"risk": config.risk.model_copy(update={"max_trades_per_week": 0})}
    )
    res, _, _ = run_one(cfg, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    assert res.trades == []
    assert res.signals_generated == 0  # account-level breach short-circuits before strategies run


def test_conflicting_directions_abstain(config, calendar):
    df = make_frame()
    plan_long = {at(df, ENTRY): dict(stop=3.0, target=6.0)}
    plan_short = {at(df, ENTRY): dict(stop=3.0, target=6.0, dir=Direction.SHORT)}
    eng = BacktestEngine(
        config,
        [Scripted(plan_long, "trend_breakout"), Scripted(plan_short, "mean_reversion")],
        calendar,
        BacktestConfig(warmup_bars=WARMUP),
    )
    res = eng.run({"AAPL": df})
    assert res.abstentions == 1
    assert res.trades == []
    assert res.signals_generated == 1


def test_confluence_threshold_blocks_single_strategy_unless_solo(config, calendar):
    df = make_frame()
    plan = {at(df, ENTRY): dict(stop=3.0, target=6.0, conf=0.55)}
    res_non_solo, _, _ = run_one(config, calendar, df, plan, solo=False)
    res_solo, _, _ = run_one(config, calendar, df, plan, solo=True)
    assert res_non_solo.abstentions == 1 and res_non_solo.trades == []
    assert res_solo.abstentions == 0 and len(res_solo.trades) == 1


def test_crisis_vix_makes_aggregator_abstain(config, calendar):
    df = make_frame()
    vix = pd.DataFrame({"ts": df.ts, "close": 80.0})
    eng, _ = make_engine(config, calendar, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    res = eng.run({"AAPL": df}, vix=vix)
    assert res.abstentions == 1
    assert res.trades == []


def test_strategy_exception_is_contained(config, calendar, caplog):
    df = make_frame()
    eng = BacktestEngine(
        config, [Boom()], calendar, BacktestConfig(warmup_bars=WARMUP, solo_mode=True)
    )
    with caplog.at_level(logging.ERROR):
        res = eng.run({"AAPL": df})
    assert res.signals_generated == 0
    assert res.trades == []
    assert "exploded" in caplog.text or "patladi" in caplog.text


def test_one_position_per_ticker_and_multi_symbol(config, calendar):
    a, b = make_frame(seed=1), make_frame(seed=2, base=50.0)
    plan_ts = at(a, ENTRY)
    plan = {plan_ts: dict(stop=3.0, target=6.0, hold=3.0)}
    eng, _ = make_engine(config, calendar, plan, max_holding_days=999)
    res = eng.run({"AAA": a, "BBB": b})
    assert sorted(t.ticker for t in res.trades) == ["AAA", "BBB"]
    # re-signalling an already-open ticker is ignored (signals evaluated only when flat)
    plan2 = {
        at(a, ENTRY): dict(stop=30.0, target=60.0),
        at(a, ENTRY + 1): dict(stop=30.0, target=60.0),
    }
    eng2, _ = make_engine(config, calendar, plan2, max_holding_days=999)
    res2 = eng2.run({"AAPL": a})
    assert len(res2.trades) == 1
    assert res2.signals_generated == 1


# --------------------------------------------------------------------------
# data guards, timeline, lookahead, determinism
# --------------------------------------------------------------------------


def test_too_short_data_raises(config, calendar):
    eng, _ = make_engine(config, calendar, {})
    with pytest.raises(ValueError, match="yeterli veri"):
        eng.run({"AAPL": make_frame(n=WARMUP - 1)})
    with pytest.raises(ValueError, match="yeterli veri"):
        eng.run({})


def test_exactly_warmup_bars_gives_empty_timeline_error(config, calendar):
    eng, _ = make_engine(config, calendar, {})
    with pytest.raises(ValueError, match="zaman cizgisi bos"):
        eng.run({"AAPL": make_frame(n=WARMUP)})


def test_timeline_skips_warmup_and_respects_start_end(config, calendar):
    df = make_frame()
    eng, _ = make_engine(config, calendar, {})
    full = eng.run({"AAPL": df})
    assert full.timestamps[0] == df.ts[WARMUP]
    assert full.timestamps[-1] == df.ts[len(df) - 1]
    assert len(full.timestamps) == len(df) - WARMUP
    part = eng.run({"AAPL": df}, start=at(df, 35), end=at(df, 45))
    assert part.timestamps[0] == df.ts[35] and part.timestamps[-1] == df.ts[45]
    with pytest.raises(ValueError, match="zaman cizgisi bos"):
        eng.run({"AAPL": df}, start=at(df, 55), end=at(df, 45))


def test_unsorted_input_is_sorted(config, calendar):
    df = make_frame()
    df.loc[ENTRY + 2, "high"] = df.loc[ENTRY, "open"] + 7
    plan = {at(df, ENTRY): dict(stop=3.0, target=6.0)}
    base, _, _ = run_one(config, calendar, df, plan)
    shuffled = df.sample(frac=1.0, random_state=3)
    other, _, _ = run_one(config, calendar, shuffled, plan)
    assert [t.pnl_usd for t in base.trades] == [t.pnl_usd for t in other.trades]


def test_decision_features_do_not_see_current_or_future_bars(config, calendar):
    """Mutating bars at/after t must not change anything the strategy sees at t."""
    df = make_frame()
    _, _, s1 = run_one(config, calendar, df, {})
    mutated = df.copy()
    t = 45
    mutated.loc[t:, ["open", "high", "low", "close"]] *= 1.5
    _, _, s2 = run_one(config, calendar, mutated, {})
    row1, row2 = s1.seen[df.ts[t]], s2.seen[df.ts[t]]
    cols = [
        c for c in row1.index if c not in {"open", "bar_open", "bar_high", "bar_low", "bar_close"}
    ]
    pd.testing.assert_series_equal(row1[cols], row2[cols])
    # but the bar's own open IS known at decision time (fill price)
    assert row2["bar_open"] == pytest.approx(row1["bar_open"] * 1.5)
    # earlier bars identical
    early = df.ts[t - 1]
    pd.testing.assert_series_equal(s1.seen[early], s2.seen[early])


def test_determinism_same_input_same_output(config, calendar):
    df = make_frame()
    df.loc[ENTRY + 2, "high"] = df.loc[ENTRY, "open"] + 7
    plan = {at(df, ENTRY): dict(stop=3.0, target=6.0)}
    r1, _, _ = run_one(config, calendar, df, plan)
    r2, _, _ = run_one(config, calendar, df.copy(), plan)
    assert r1.trades == r2.trades
    assert r1.equity_curve == r2.equity_curve
    assert r1.timestamps == r2.timestamps
    assert r1.metrics == r2.metrics
    # same engine twice
    eng, _ = make_engine(config, calendar, plan)
    a = eng.run({"AAPL": df})
    b = eng.run({"AAPL": df})
    assert a.trades == b.trades and a.equity_curve == b.equity_curve


@settings(deadline=None, max_examples=15)
@given(stop=st.floats(1.0, 6.0), target=st.floats(1.0, 12.0))
def test_equity_curve_consistent_with_trades(stop, target):
    from src.config.loader import load_config

    cfg = load_config(cli_env="paper", env={"RUKI_ENV": "paper"})
    cal = MarketCalendar("NYSE")
    df = make_frame()
    df.loc[ENTRY + 2, "high"] = df.loc[ENTRY, "open"] + 8
    res, _, _ = run_one(cfg, cal, df, {at(df, ENTRY): dict(stop=stop, target=target)})
    init = cfg.capital.initial_equity_usd
    assert res.metrics.final_equity == pytest.approx(init + sum(t.pnl_usd for t in res.trades))
    assert res.equity_curve[-1] == pytest.approx(res.metrics.final_equity)
    assert res.metrics.trade_count == len(res.trades)
    for t in res.trades:
        assert t.closed_at >= t.opened_at
        assert t.cost_usd >= 0


# --------------------------------------------------------------------------
# helpers: evaluation time, benchmark context, summary, metrics
# --------------------------------------------------------------------------


def test_evaluation_time_daily_maps_to_session_open_plus_blackout(config, calendar):
    eng, _ = make_engine(config, calendar, {})
    ts = pd.Timestamp("2025-03-04", tz="UTC").to_pydatetime()  # Tuesday
    got = eng._evaluation_time(ts)
    sess = calendar.sessions_between(ts.date(), ts.date())[0]
    assert got == sess.open_utc + timedelta(minutes=config.blackouts.session_open_minutes + 1)
    assert eng._eval_time_cache[ts] == got
    # weekend: no session -> unchanged
    sat = pd.Timestamp("2025-03-08", tz="UTC").to_pydatetime()
    assert eng._evaluation_time(sat) == sat
    # non-daily timeframe: untouched
    eng2, _ = make_engine(config, calendar, {}, timeframe="5m")
    assert eng2._evaluation_time(ts) == ts


def test_benchmark_context_maps_returns_vix_and_handles_none(config, calendar):
    eng, _ = make_engine(config, calendar, {})
    ts = pd.bdate_range("2025-01-02", periods=3, tz="UTC")
    bench = pd.DataFrame({"ts": ts, "close": [100.0, 110.0, 99.0]})
    vix = pd.DataFrame({"ts": ts, "close": [15.0, 16.0, 17.0]})
    ctx = eng._benchmark_context(bench, vix)
    assert ctx["index_return"][ts[0]] is None
    assert ctx["index_return"][ts[1]] == pytest.approx(0.10)
    assert ctx["index_return"][ts[2]] == pytest.approx(-0.10)
    assert ctx["vix"][ts[2]] == 17.0 and ctx["bench_close"][ts[1]] == 110.0
    empty = eng._benchmark_context(None, pd.DataFrame())
    assert empty == {"index_return": {}, "vix": {}, "bench_close": {}}


def test_summary_mentions_funnel_counts(config, calendar):
    df = make_frame()
    df.loc[ENTRY + 2, "high"] = df.loc[ENTRY, "open"] + 7
    res, _, _ = run_one(config, calendar, df, {at(df, ENTRY): dict(stop=3.0, target=6.0)})
    assert isinstance(res, BacktestResult)
    s = res.summary()
    assert "1 aday" in s and "1 islem" in s and "BACKTEST SONUCU" in s


def test_sectors_flow_into_engine(config, calendar):
    eng = BacktestEngine(
        config,
        [Scripted({})],
        calendar,
        BacktestConfig(warmup_bars=WARMUP, solo_mode=True),
        sectors={"AAPL": "tech"},
    )
    assert eng.sectors == {"AAPL": "tech"}
    assert eng.bt.solo_mode and eng.aggregator.threshold == 0.0
    default = BacktestEngine(config, [Scripted({})], calendar)
    assert default.bt.initial_equity == config.capital.initial_equity_usd
    assert default.aggregator.threshold == config.signals.confluence_threshold


def _tr(pnl, strategy="s", regime="trend", cost=1.0, spread=0.5):
    return TradeRecord(
        ticker="X",
        strategy=strategy,
        regime=regime,
        direction="long",
        pnl_usd=pnl,
        entry_price=100,
        exit_price=101,
        size=1,
        holding_days=1,
        cost_usd=cost,
        spread_usd=spread,
        exit_reason="target",
    )


def test_metrics_on_known_trade_sequence():
    trades = [_tr(30), _tr(-10), _tr(-10), _tr(-10), _tr(20), _tr(-20)]
    curve = [1000, 1030, 1020, 1010, 1000, 1020, 1000]
    m = compute_metrics(trades, curve, 1000.0, days=365.25)
    assert m.trade_count == 6
    assert m.profit_factor == pytest.approx(50 / 50)
    assert m.win_rate == pytest.approx(2 / 6)
    assert m.longest_losing_streak == 3
    assert m.avg_win_loss_ratio == pytest.approx(25 / 12.5)
    assert m.max_drawdown_pct == pytest.approx(30 / 1030)
    assert m.final_equity == 1000 and m.total_return_pct == 0.0
    assert m.cagr == pytest.approx(0.0, abs=1e-9)
    assert m.total_cost_paid == 6.0 and m.total_spread_paid == 3.0
    assert m.by_strategy_regime["s"]["trend"]["trades"] == 6
    ok, fails = m.passes_phase1_gate()
    assert not ok and fails
    ok3, fails3 = m.passes_phase3_gate()
    assert not ok3 and len(fails3) == 2


def test_metrics_edge_cases_no_trades_and_no_losses():
    m = compute_metrics([], [], 1000.0, days=10)
    assert (m.trade_count, m.profit_factor, m.win_rate, m.final_equity) == (0, 0.0, 0.0, 1000.0)
    m2 = compute_metrics([_tr(5), _tr(7)], [1000, 1005, 1012], 1000.0, days=10)
    assert m2.profit_factor == 999.0
    assert m2.avg_win_loss_ratio == 0.0
    assert m2.max_drawdown_pct == 0.0
