"""Characterization tests for the live position book (PaperEngine).

No network, no real store: orders/brokers are stubs, FX is monkeypatched.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.backtest.paper_engine import PaperEngine, PaperEngineState, PaperPosition
from src.core.types import Direction
from src.execution.broker_base import BrokerPosition, OrderResult, OrderStatus
from src.execution.order_manager import ExecutionOutcome
from src.risk.engine import RiskDecision, Verdict
from src.risk.sizing import calculate_size
from tests.conftest import make_signal
from tests.test_trade_book import _ac, _broker_ve_emir


@pytest.fixture(autouse=True)
def _no_fx_network(monkeypatch):
    """`_chf_rate` would hit the FX provider; pin it."""
    monkeypatch.setattr("src.data.fx.rate_for", lambda when, base="USD", quote="CHF": 0.9)


class _Orders:
    """OrderManager stub returning a scripted outcome / close result."""

    def __init__(self, result: OrderResult | None, close_result: OrderResult | None = None):
        self.result = result
        self.close_result = close_result
        self.closed: list[str] = []

    def submit(self, signal, size, epic):  # noqa: ANN001
        return ExecutionOutcome(
            submitted=self.result is not None, result=self.result, request=None, attempts=1
        )

    def close(self, deal_id, size=None):  # noqa: ANN001
        self.closed.append(deal_id)
        return self.close_result


def _decision(config, signal, size=2000.0):  # noqa: ANN001
    sz = calculate_size(signal, size, config.risk, margin_rate=0.20)
    return RiskDecision(verdict=Verdict.APPROVE, signal=signal, size=sz)


def _filled(price, size=5.0, deal="D1"):  # noqa: ANN001
    return OrderResult("ref", OrderStatus.FILLED, deal, size, price)


class _Store:
    def __init__(self):
        self.saved, self.closed = [], []

    def save(self, position, epic):  # noqa: ANN001
        self.saved.append((position.signal.ticker, epic))

    def mark_closed(self, ticker, deal):  # noqa: ANN001
        self.closed.append((ticker, deal))


# --- open_position ---------------------------------------------------


def test_open_rejects_unapproved_decision(config):
    broker, orders = _broker_ve_emir(config)
    e = PaperEngine(config, broker, orders)
    sig = make_signal()
    with pytest.raises(ValueError):
        e.open_position(sig, RiskDecision(verdict=Verdict.REJECT, signal=sig), "AAPL")


def test_open_rejects_duplicate_ticker(config):
    broker, orders = _broker_ve_emir(config)
    e = PaperEngine(config, broker, orders)
    _ac(e, config)
    with pytest.raises(ValueError):
        _ac(e, config)


def test_open_records_position_counters_and_slippage(config):
    broker, orders = _broker_ve_emir(config)
    store, changes = _Store(), []
    e = PaperEngine(
        config, broker, orders, position_store=store, on_state_change=lambda: changes.append(1)
    )
    _ac(e, config)
    pos = e.state.positions["AAPL"]
    assert pos.currency == "USD" and pos.chf_rate_open == 0.9
    assert pos.expected_price == 100.0
    assert e.state.trades_this_week == 1
    assert store.saved == [("AAPL", "AAPL")] and changes == [1]
    assert len(e.costs.observations) == 1
    assert pos.notional == pytest.approx(abs(pos.size * pos.entry_price))


def test_unfilled_order_leaves_no_position(config):
    sig = make_signal()
    orders = _Orders(OrderResult("ref", OrderStatus.REJECTED, reject_reason="x"))
    e = PaperEngine(config, None, orders)
    out = e.open_position(sig, _decision(config, sig), "AAPL")
    assert not out.is_filled
    assert e.state.positions == {} and e.state.trades_this_week == 0
    assert e.costs.observations == []


def test_missing_fill_price_falls_back_to_signal_and_skips_slippage(config):
    sig = make_signal(entry=100.0)
    e = PaperEngine(config, None, _Orders(_filled(None)))
    e.open_position(sig, _decision(config, sig), "AAPL")
    assert e.state.positions["AAPL"].entry_price == 100.0
    assert e.costs.observations == []  # no fabricated zero-slippage sample


def test_entry_price_resolver_used_when_fill_price_missing(config):
    sig = make_signal(entry=100.0)
    e = PaperEngine(config, None, _Orders(_filled(None)))
    seen = []
    e.entry_price_resolver = lambda t, d: seen.append((t, d)) or 100.5
    e.open_position(sig, _decision(config, sig), "AAPL")
    assert seen == [("AAPL", "D1")]
    assert e.state.positions["AAPL"].entry_price == 100.5
    obs = e.costs.observations
    assert len(obs) == 1 and obs[0].filled_price == 100.5


def test_entry_price_resolver_failure_falls_back(config):
    sig = make_signal(entry=100.0)
    e = PaperEngine(config, None, _Orders(_filled(None)))

    def boom(t, d):  # noqa: ANN001
        raise RuntimeError("down")

    e.entry_price_resolver = boom
    e.open_position(sig, _decision(config, sig), "AAPL")
    assert e.state.positions["AAPL"].entry_price == 100.0
    assert e.costs.observations == []


def test_entry_price_resolver_not_consulted_when_price_present(config):
    sig = make_signal(entry=100.0)
    e = PaperEngine(config, None, _Orders(_filled(100.2)))
    e.entry_price_resolver = lambda t, d: pytest.fail("must not be called")
    e.open_position(sig, _decision(config, sig), "AAPL")
    assert e.state.positions["AAPL"].entry_price == 100.2


def test_partial_fill_flagged_and_slippage_sign(config):
    sig = make_signal(entry=100.0)
    req = _decision(config, sig).size.size
    e = PaperEngine(config, None, _Orders(_filled(100.3, size=req / 2)))
    e.open_position(sig, _decision(config, sig), "AAPL")
    pos = e.state.positions["AAPL"]
    assert pos.is_partial and pos.size == pytest.approx(req / 2)
    assert pos.entry_slippage == pytest.approx(0.3)  # long paying more = adverse


def test_short_entry_slippage_sign(config):
    sig = make_signal(direction=Direction.SHORT, entry=100.0)
    e = PaperEngine(config, None, _Orders(_filled(99.7)))
    e.open_position(sig, _decision(config, sig), "AAPL")
    assert e.state.positions["AAPL"].entry_slippage == pytest.approx(0.3)


def test_chf_rate_none_when_fx_fails(config, monkeypatch):
    def boom(*a, **k):  # noqa: ANN002, ANN003
        raise RuntimeError("no fx")

    monkeypatch.setattr("src.data.fx.rate_for", boom)
    sig = make_signal()
    e = PaperEngine(config, None, _Orders(_filled(100.0)))
    e.open_position(sig, _decision(config, sig), "AAPL")
    assert e.state.positions["AAPL"].chf_rate_open is None  # never invented


def test_chf_rate_identity_when_same_currency(config):
    cap = config.capital.model_copy(update={"base_currency": config.capital.trading_currency})
    cfg = config.model_copy(update={"capital": cap})
    e = PaperEngine(cfg, None, _Orders(None))
    assert e._chf_rate(datetime.now(UTC).date()) == 1.0


# --- adopt_position --------------------------------------------------


def _bp(**kw):  # noqa: ANN003
    base = dict(
        broker_deal_id="B1",
        epic="AAPL",
        ticker="AAPL",
        direction=Direction.LONG,
        size=3.0,
        entry_price=101.0,
        stop_price=96.0,
        take_profit=110.0,
    )
    base.update(kw)
    return BrokerPosition(**base)


def test_adopt_uses_broker_price_stop_and_target(config):
    sig = make_signal(entry=100.0)
    store = _Store()
    e = PaperEngine(config, None, _Orders(None), position_store=store)
    e.adopt_position(sig, _bp())
    p = e.state.positions["AAPL"]
    assert (p.entry_price, p.stop, p.target, p.size) == (101.0, 96.0, 110.0, 3.0)
    assert p.expected_price == 100.0 and p.broker_deal_id == "B1"
    assert e.state.trades_this_week == 1 and store.saved == [("AAPL", "AAPL")]


def test_adopt_falls_back_to_signal_levels_when_broker_has_none(config):
    sig = make_signal(entry=100.0, stop=95.0, target=108.0)
    e = PaperEngine(config, None, _Orders(None))
    e.adopt_position(sig, _bp(stop_price=None, take_profit=None))
    p = e.state.positions["AAPL"]
    assert (p.stop, p.target) == (95.0, 108.0)


def test_adopt_preserves_entry_ts_and_count_trade_false(config):
    sig = make_signal()
    ts = datetime(2026, 9, 10, 14, 17, tzinfo=UTC)
    e = PaperEngine(config, None, _Orders(None))
    e.adopt_position(sig, _bp(), entry_ts=ts, count_trade=False)
    assert e.state.positions["AAPL"].entry_ts == ts
    assert e.state.trades_this_week == 0


def test_adopt_is_noop_if_already_tracked(config):
    sig = make_signal()
    e = PaperEngine(config, None, _Orders(None))
    e.adopt_position(sig, _bp(size=3.0))
    e.adopt_position(sig, _bp(size=99.0, broker_deal_id="B2"))
    p = e.state.positions["AAPL"]
    assert p.size == 3.0 and p.broker_deal_id == "B1" and e.state.trades_this_week == 1


# --- close_position / pnl_to_account ---------------------------------


def _engine_with_pos(config, **kw):  # noqa: ANN003
    sig = make_signal(entry=100.0, stop=96.5, target=107.0)
    orders = _Orders(_filled(100.0, size=10.0), kw.pop("close_result", None))
    e = PaperEngine(config, None, orders, **kw)
    e.broker = type("B", (), {"get_positions": staticmethod(lambda: [])})()
    e.open_position(sig, _decision(config, sig), "AAPL")
    return e, orders


def test_close_unknown_ticker_returns_none(config):
    e, _ = _engine_with_pos(config)
    assert e.close_position("NOPE") is None


def test_close_long_pnl_equity_and_counters(config):
    e, orders = _engine_with_pos(config, close_result=_filled(103.0, size=10.0))
    start = e.state.equity
    rec = e.close_position("AAPL", reason="manual")
    assert rec.exit_price == 103.0 and rec.exit_reason == "manual"
    gross = 3.0 * 10.0
    assert rec.pnl_usd == pytest.approx(gross - rec.cost_usd)
    assert e.state.equity == pytest.approx(start + rec.pnl_usd)
    assert e.state.realized_pnl_today == pytest.approx(rec.pnl_usd)
    assert e.state.realized_pnl_week == pytest.approx(rec.pnl_usd)
    assert e.state.peak_equity == pytest.approx(max(start, e.state.equity))
    assert e.state.equity_curve == [e.state.equity]
    assert e.state.calibration_outcomes == [1] and e.state.calibration_predictions == [0.7]
    assert "AAPL" not in e.state.positions and orders.closed == ["D1"]


def test_close_short_loss_sign(config):
    sig = make_signal(direction=Direction.SHORT, entry=100.0)
    e = PaperEngine(config, None, _Orders(_filled(100.0, size=10.0)))
    e.open_position(sig, _decision(config, sig), "AAPL")
    rec = e.close_position("AAPL", reason="x", price=102.0, skip_broker=True)
    assert rec.pnl_usd < -19.0  # 2.0 x 10 adverse + costs
    assert e.state.calibration_outcomes == [0]


def test_skip_broker_never_touches_broker_and_uses_given_price(config):
    e, orders = _engine_with_pos(config)
    rec = e.close_position("AAPL", reason="stop", price=96.5, skip_broker=True)
    assert orders.closed == [] and rec.exit_price == 96.5


def test_exit_price_defaults_to_entry_when_unknown(config):
    e, _ = _engine_with_pos(config)
    rec = e.close_position("AAPL", skip_broker=True)
    assert rec.exit_price == 100.0
    assert rec.pnl_usd <= 0  # zero gross, costs only


def test_exit_price_resolver_error_falls_back_to_entry(config):
    e, _ = _engine_with_pos(config)

    def boom(p):  # noqa: ANN001
        raise RuntimeError

    e.exit_price_resolver = boom
    assert e.close_position("AAPL", skip_broker=True).exit_price == 100.0


def test_close_fails_loudly_when_broker_state_unknown(config):
    e, _ = _engine_with_pos(
        config, close_result=OrderResult("r", OrderStatus.REJECTED, reject_reason="500")
    )

    def boom():
        raise OSError("net")

    e.broker = type("B", (), {"get_positions": staticmethod(boom)})()
    with pytest.raises(RuntimeError):
        e.close_position("AAPL")
    assert "AAPL" in e.state.positions and e.state.closed == []


def test_pending_close_with_level_used_when_broker_no_longer_has_position(config):
    pend = OrderResult("r", OrderStatus.PENDING, filled_price=98.0)
    e, _ = _engine_with_pos(config, close_result=pend)
    assert e.close_position("AAPL").exit_price == 98.0


def test_pnl_to_account_converter_applied_to_equity_not_record(config):
    e, _ = _engine_with_pos(config, pnl_to_account=lambda pnl, pos: pnl * 0.5)
    start = e.state.equity
    rec = e.close_position("AAPL", price=105.0, skip_broker=True)
    assert e.state.equity == pytest.approx(start + rec.pnl_usd * 0.5)
    assert e.state.realized_pnl_today == pytest.approx(rec.pnl_usd * 0.5)


def test_pnl_to_account_failure_falls_back_to_identity(config):
    def boom(pnl, pos):  # noqa: ANN001
        raise RuntimeError("no fx")

    e, _ = _engine_with_pos(config, pnl_to_account=boom)
    start = e.state.equity
    rec = e.close_position("AAPL", price=105.0, skip_broker=True)
    assert e.state.equity == pytest.approx(start + rec.pnl_usd)


def test_on_trade_closed_hook_failure_does_not_block_close(config):
    calls = []

    def hook(pos, rec):  # noqa: ANN001
        calls.append(rec.ticker)
        raise RuntimeError("analysis broke")

    store = _Store()
    e, _ = _engine_with_pos(config, on_trade_closed=hook, position_store=store)
    assert e.close_position("AAPL", price=101.0, skip_broker=True) is not None
    assert calls == ["AAPL"] and store.closed == [("AAPL", "D1")]


def test_trade_store_receives_context_before_pnl(config):
    got = {}

    class TS:
        def save(self, **kw):  # noqa: ANN003
            got.update(kw)

    e, _ = _engine_with_pos(config, trade_store=TS())
    e.state.peak_equity = e.state.equity * 1.1
    e.close_position("AAPL", price=120.0, skip_broker=True)
    assert got["equity_at_open"] == pytest.approx(e.state.equity - e.state.closed[0].pnl_usd)
    assert got["drawdown_at_open"] == pytest.approx(1 - 1 / 1.1)
    assert got["leverage_used"] == pytest.approx(got["position"].notional / got["equity_at_open"])


def test_state_change_hook_exception_swallowed(config):
    def boom():
        raise RuntimeError

    e, _ = _engine_with_pos(config, on_state_change=boom)
    assert e.close_position("AAPL", price=101.0, skip_broker=True) is not None


# --- mark_to_market / check_exits ------------------------------------


def test_mark_to_market_long_and_missing_price(config):
    e, _ = _engine_with_pos(config)
    eq = e.state.equity
    assert e.mark_to_market({"AAPL": 102.0}) == pytest.approx(eq + 20.0)
    assert e.mark_to_market({}) == pytest.approx(eq)
    assert e.state.peak_equity == pytest.approx(eq + 20.0)


def test_check_exits_stop_target_and_between(config):
    e, _ = _engine_with_pos(config, close_result=_filled(96.5, size=10.0))
    assert e.check_exits({"AAPL": 100.0}) == [] and e.check_exits({}) == []
    (rec,) = e.check_exits({"AAPL": 96.0})
    assert rec.exit_reason == "stop" and rec.exit_price == 96.5  # fills at stop level

    e2, _ = _engine_with_pos(config, close_result=_filled(107.0, size=10.0))
    (rec2,) = e2.check_exits({"AAPL": 107.0})
    assert rec2.exit_reason == "target" and rec2.exit_price == 107.0


def test_check_exits_short_directions(config):
    sig = make_signal(direction=Direction.SHORT, entry=100.0)
    e = PaperEngine(config, None, _Orders(_filled(100.0), _filled(103.5)))
    e.open_position(sig, _decision(config, sig), "AAPL")
    assert e.check_exits({"AAPL": 99.0}) == []
    (rec,) = e.check_exits({"AAPL": 103.6})
    assert rec.exit_reason == "stop"


# --- counters / portfolio state --------------------------------------


def test_roll_counters_day_and_week_reset_forward_only():
    st = PaperEngineState(equity=1000.0, peak_equity=1000.0)
    mon = datetime(2026, 3, 2, 16, 0, tzinfo=UTC)
    st.roll_counters(mon)
    st.realized_pnl_today, st.realized_pnl_week, st.trades_this_week = -5.0, -5.0, 3
    st.roll_counters(mon + timedelta(days=1))  # Tue: day resets, week stays
    assert (st.realized_pnl_today, st.realized_pnl_week, st.trades_this_week) == (0.0, -5.0, 3)
    st.roll_counters(mon - timedelta(days=3))  # backwards: no-op
    assert st.trades_this_week == 3
    st.roll_counters(mon + timedelta(days=7))  # next ISO week
    assert (st.realized_pnl_week, st.trades_this_week) == (0.0, 0)


def test_roll_counters_uses_market_day_not_utc_day():
    st = PaperEngineState(equity=1.0, peak_equity=1.0)
    st.roll_counters(datetime(2026, 3, 3, 23, 0, tzinfo=UTC))  # 18:00 ET Tue
    st.realized_pnl_today = -1.0
    st.roll_counters(datetime(2026, 3, 4, 3, 0, tzinfo=UTC))  # 22:00 ET still Tue
    assert st.realized_pnl_today == -1.0


def test_to_portfolio_state_margin_override(config):
    e, _ = _engine_with_pos(config)
    at = datetime(2026, 3, 3, 16, 0, tzinfo=UTC)
    ps = e.state.to_portfolio_state(config, at)
    assert ps.positions[0].margin_rate == config.risk.default_margin_rate
    ps2 = e.state.to_portfolio_state(config, at, margin_rate_for=lambda t, d: 0.5)
    assert ps2.positions[0].margin_rate == 0.5 and ps2.as_of == at


# --- metrics / gates -------------------------------------------------


def test_metrics_empty_and_phase3_gate_fails(config):
    e = PaperEngine(config, None, _Orders(None))
    ok, failures = e.phase3_gate()
    assert not ok and any("kapanmis islem" in f for f in failures)


def test_divergence_vs_backtest_zero_when_identical(config):
    e = PaperEngine(config, None, _Orders(None))
    d = e.divergence_vs_backtest(e.metrics())
    assert d["worst_divergence"] == 0.0 and d["within_gate"] is True


def test_paper_position_is_partial_boundary():
    sig = make_signal()
    kw = dict(
        signal=sig,
        requested_size=10.0,
        entry_price=1.0,
        expected_price=1.0,
        entry_ts=datetime.now(UTC),
        stop=0.0,
        target=2.0,
        sector=None,
        broker_deal_id=None,
        entry_cost=0.0,
        spread_cost=0.0,
    )
    assert not PaperPosition(size=10.0 - 1e-12, **kw).is_partial
    assert PaperPosition(size=9.0, **kw).is_partial
