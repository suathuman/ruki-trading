"""Orkestrator karakterizasyon testleri.

Amac: `src/orchestrator.py` ileride bolunebilsin diye MEVCUT davranisi
sabitlemek. Testler sonuc/durum/cagri dogrular (kayit metni degil);
ag ve gercek uyku yoktur, dosya sistemi yalnizca tmp_path'tir.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

import src.orchestrator as orch_mod
from src.config.schema import Regime
from src.core.types import Direction, MarketContext
from src.execution.broker_base import (
    BrokerError,
    BrokerPosition,
    OrderResult,
    OrderStatus,
)
from src.execution.mock_broker import MockBroker, MockMarket
from src.execution.order_manager import ExecutionOutcome
from src.monitoring.metrics import REGISTRY
from src.orchestrator import Candidate, InflightOrder, Orchestrator
from src.risk.engine import RiskDecision, Verdict
from src.risk.sizing import calculate_size
from src.signals.aggregator import Abstention, AggregatedSignal
from tests.conftest import MID_SESSION, make_signal

NOW = MID_SESSION


@pytest.fixture
def orch(config, calendar, tmp_path, monkeypatch):
    broker = MockBroker(equity=config.capital.initial_equity_usd)
    for ticker in ("AAPL", "XOM", "JNJ"):
        broker.set_market(MockMarket(ticker, price=100.0))
    o = Orchestrator(config, broker=broker, calendar=calendar)
    o.broker.connect()
    # Nabiz dosyasi gercek data/ klasorune yazilmasin.
    monkeypatch.setattr(orch_mod, "HEARTBEAT_FILE", tmp_path / "hb" / "heartbeat")
    return o


def _ctx(ticker: str = "AAPL") -> MarketContext:
    row = pd.Series({
        "atr_14": 2.0, "adx": 25.0, "atr_percentile": 50.0,
        "ema_9": 101.0, "ema_21": 100.0, "ema_50": 99.0, "realized_vol_20": 0.3,
    })
    return MarketContext(
        ticker=ticker, ts=NOW, decision=row, regime=Regime.TREND,
        sector="technology", reference_price=100.0,
    )


class _Strat:
    """Sabit sinyal ureten (veya patlayan) sahte strateji."""

    def __init__(self, signal=None, boom=False, name="stub"):  # noqa: ANN001
        self.signal, self.boom, self.name = signal, boom, name
        self.calls = 0

    def evaluate(self, ctx):  # noqa: ANN001
        self.calls += 1
        if self.boom:
            raise RuntimeError("strategy blew up")
        return self.signal


def _decision(signal, config, equity=2000.0):  # noqa: ANN001
    size = calculate_size(signal, equity, config.risk, margin_rate=0.20)
    return RiskDecision(verdict=Verdict.APPROVE, signal=signal, size=size)


def _cost(passed=True):  # noqa: ANN001
    return SimpleNamespace(
        passed=passed, expected_value_usd=42.0, cost_usd=1.0,
        cost=SimpleNamespace(spread_usd=0.5),
    )


def _pending_outcome(submitted=True):  # noqa: ANN001
    result = OrderResult("ref", OrderStatus.PENDING) if submitted else None
    return ExecutionOutcome(submitted=submitted, result=result, request=None, attempts=1)


def _wire_happy_path(o, monkeypatch, signal=None, stub_open=True):  # noqa: ANN001
    """Tum kapilari gecen zincir; `_open_position` cagrilari kaydedilir."""
    signal = signal or make_signal(ticker="AAPL")
    o.strategies = [_Strat(signal)]
    monkeypatch.setattr(
        o.aggregator, "aggregate",
        lambda ctx, sigs, mult: AggregatedSignal(signal, 1.0, ["stub"], {}),
    )
    monkeypatch.setattr(o.cost_filter, "evaluate", lambda *a, **k: _cost(True))
    decision = _decision(signal, o.config)
    monkeypatch.setattr(o.risk, "evaluate", lambda **k: decision)
    opened = []
    if stub_open:
        monkeypatch.setattr(o, "_open_position", lambda *a: opened.append(a))
    o.state.candidates = [Candidate("AAPL", 1.0, "technology", _ctx())]
    return signal, decision, opened


# ---------------------------------------------------------------------------
# Aday degerlendirme
# ---------------------------------------------------------------------------
class TestEvaluateCandidates:
    def test_happy_path_reaches_open_with_gate_outputs(self, orch, monkeypatch):
        signal, decision, opened = _wire_happy_path(orch, monkeypatch)
        orch._evaluate_candidates(NOW)
        assert len(opened) == 1
        sig, dec, ctx, _portfolio, cost, sector = opened[0]
        assert sig is signal and dec is decision
        assert ctx.ticker == "AAPL" and sector == "technology"
        assert cost.passed

    def test_no_candidates_is_a_noop(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        orch.state.candidates = []
        orch._evaluate_candidates(NOW)
        assert opened == []

    def test_candidate_with_open_position_is_skipped(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        sig = make_signal(ticker="AAPL")
        outcome = orch.paper.open_position(
            signal=sig, decision=_decision(sig, orch.config), epic="AAPL",
        )
        assert outcome.is_filled and "AAPL" in orch.paper.state.positions
        orch._evaluate_candidates(NOW)
        assert opened == []
        assert orch.strategies[0].calls == 0

    def test_inflight_lock_blocks_evaluation_entirely(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        orch._inflight_orders["AAPL"] = InflightOrder(
            at=orch_mod.now_utc(), signal=make_signal(), decision=None,
            sector=None, estimated_cost=0.0, spread_cost=0.0,
        )
        orch._evaluate_candidates(orch_mod.now_utc())
        assert opened == []
        assert orch.strategies[0].calls == 0

    def test_candidate_without_context_is_skipped(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        orch.state.candidates = [Candidate("AAPL", 1.0, None, None)]
        orch._evaluate_candidates(NOW)
        assert opened == []

    def test_no_strategy_signal_means_nothing_happens(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        orch.strategies = [_Strat(None)]
        before = REGISTRY.counter("raw_signals")
        orch._evaluate_candidates(NOW)
        assert opened == []
        assert REGISTRY.counter("raw_signals") == before

    def test_crashing_strategy_is_isolated_and_counted(self, orch, monkeypatch):
        signal, _, opened = _wire_happy_path(orch, monkeypatch)
        orch.strategies = [_Strat(boom=True, name="bad"), _Strat(signal)]
        before = REGISTRY.counter("strategy_errors")
        orch._evaluate_candidates(NOW)
        assert REGISTRY.counter("strategy_errors") == before + 1
        assert len(opened) == 1  # saglam strateji yine de calisir

    def test_abstention_is_counted_and_skips(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        monkeypatch.setattr(
            orch.aggregator, "aggregate", lambda *a: Abstention("AAPL", "weak"),
        )
        before = REGISTRY.counter("abstentions")
        orch._evaluate_candidates(NOW)
        assert REGISTRY.counter("abstentions") == before + 1
        assert opened == []

    def test_unknown_fx_rate_refuses_to_trade(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        monkeypatch.setattr(orch.fx, "rate", lambda ccy: None)
        before = REGISTRY.counter("rejected_fx_unknown")
        orch._evaluate_candidates(NOW)
        assert REGISTRY.counter("rejected_fx_unknown") == before + 1
        assert opened == []

    def test_daily_signal_cap_blocks_and_resets_next_day(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        cap = orch.config.signals.max_signals_per_day
        orch._signals_day = orch._signal_day(NOW)
        orch._signals_today = cap
        orch._evaluate_candidates(NOW)
        assert opened == []
        # Ertesi gun sayac sifirlanir ve zincir yeniden acilir.
        orch._evaluate_candidates(NOW + timedelta(days=1))
        assert len(opened) == 1
        assert orch._signals_today == 0

    def test_non_viable_provisional_size_skips(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        monkeypatch.setattr(
            orch_mod, "calculate_size", lambda *a, **k: SimpleNamespace(is_viable=False),
        )
        orch._evaluate_candidates(NOW)
        assert opened == []

    def test_cost_gate_rejection_skips_before_risk(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        monkeypatch.setattr(orch.cost_filter, "evaluate", lambda *a, **k: _cost(False))
        risk_calls = []
        monkeypatch.setattr(orch.risk, "evaluate", lambda **k: risk_calls.append(k))
        before = REGISTRY.counter("rejected_cost")
        orch._evaluate_candidates(NOW)
        assert REGISTRY.counter("rejected_cost") == before + 1
        assert risk_calls == [] and opened == []

    def test_risk_veto_is_final(self, orch, monkeypatch):
        signal, _, opened = _wire_happy_path(orch, monkeypatch)
        monkeypatch.setattr(
            orch.risk, "evaluate",
            lambda **k: RiskDecision(verdict=Verdict.REJECT, signal=signal),
        )
        before = REGISTRY.counter("rejected_risk")
        orch._evaluate_candidates(NOW)
        assert REGISTRY.counter("rejected_risk") == before + 1
        assert opened == []

    def test_risk_receives_candidate_sector_and_fx(self, orch, monkeypatch):
        _, decision, _ = _wire_happy_path(orch, monkeypatch)
        seen = {}

        def capture(**kw):  # noqa: ANN003
            seen.update(kw)
            return decision

        monkeypatch.setattr(orch.risk, "evaluate", capture)
        orch._evaluate_candidates(NOW)
        assert seen["sector"] == "technology"
        assert seen["fx_rate"] == 1.0
        assert seen["at"] == NOW
        # akis yok (mock) -> tazelik kapisi uygulanmaz
        assert seen["data_age_seconds"] is None


# ---------------------------------------------------------------------------
# Emir acma yolu
# ---------------------------------------------------------------------------
class TestOpenPosition:
    def _call(self, o, signal=None):  # noqa: ANN001
        signal = signal or make_signal(ticker="AAPL")
        decision = _decision(signal, o.config)
        o._open_position(signal, decision, _ctx(), o._portfolio_state(NOW), _cost(), "technology")
        return signal

    def test_filled_order_creates_position_and_counts(self, orch):
        week = orch.state.trades_this_week
        opened = REGISTRY.counter("positions_opened")
        self._call(orch)
        assert "AAPL" in orch.paper.state.positions
        assert orch._signals_today == 1
        assert orch.state.trades_this_week == week + 1
        assert REGISTRY.counter("positions_opened") == opened + 1
        assert "AAPL" not in orch._inflight_orders
        assert orch.broker.get_positions()

    def test_venue_closed_sends_no_order(self, orch, monkeypatch):
        hours = SimpleNamespace(is_open=lambda ts: False, describe=lambda: "closed")
        monkeypatch.setattr(
            orch.instruments, "get", lambda t: SimpleNamespace(opening_hours=hours, epic=t),
        )
        before = REGISTRY.counter("rejected_venue_closed")
        self._call(orch)
        assert REGISTRY.counter("rejected_venue_closed") == before + 1
        assert not orch.paper.state.positions
        assert not orch.broker.get_positions()

    def test_pending_order_locks_ticker_without_counting_a_trade(self, orch, monkeypatch):
        monkeypatch.setattr(orch.paper, "open_position", lambda **k: _pending_outcome(True))
        signal = self._call(orch)
        lock = orch._inflight_orders["AAPL"]
        assert lock.signal is signal
        assert lock.estimated_cost == 1.0 and lock.spread_cost == 0.5
        assert orch._signals_today == 0
        assert orch.state.trades_this_week == 0
        assert not orch.paper.state.positions

    def test_pending_order_is_not_resent_by_next_evaluation(self, orch, monkeypatch):
        """DELL olayi: ucustaki emir ikinci emre yol acmamali."""
        sent = []

        def fake_open(**k):  # noqa: ANN003
            sent.append(k["signal"].ticker)
            return _pending_outcome(True)

        _wire_happy_path(orch, monkeypatch, stub_open=False)
        monkeypatch.setattr(orch.paper, "open_position", fake_open)
        monkeypatch.setattr(orch_mod, "now_utc", lambda: NOW)

        for _ in range(5):
            orch._evaluate_candidates(NOW)
        assert sent == ["AAPL"]

    def test_unsubmitted_order_leaves_no_lock(self, orch, monkeypatch):
        monkeypatch.setattr(orch.paper, "open_position", lambda **k: _pending_outcome(False))
        self._call(orch)
        assert orch._inflight_orders == {}
        assert orch._signals_today == 0

    def test_successful_fill_clears_a_stale_lock(self, orch):
        orch._inflight_orders["AAPL"] = InflightOrder(
            at=NOW, signal=make_signal(), decision=None, sector=None,
            estimated_cost=0.0, spread_cost=0.0,
        )
        self._call(orch)
        assert "AAPL" not in orch._inflight_orders

    def test_unknown_outcome_from_broker_becomes_pending_lock(self, orch, monkeypatch):
        """Gercek OrderManager yolu: POST sonrasi baglanti kopmasi -> kilit."""
        def boom(request):  # noqa: ANN001
            raise ConnectionError("timeout after POST")

        monkeypatch.setattr(orch.broker, "place_order", boom)
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [])
        monkeypatch.setattr(orch.orders, "_sleep", lambda s: None, raising=False)
        self._call(orch)
        assert "AAPL" in orch._inflight_orders
        assert orch._signals_today == 0


# ---------------------------------------------------------------------------
# Ortak yardimcilar (bakim / mutabakat / yasam dongusu)
# ---------------------------------------------------------------------------
class _Notifier:
    """AlertLog yerine gecen kaydedici."""

    def __init__(self):
        self.sent, self.warnings, self.criticals = [], [], []

    def send(self, text, *a, **k):  # noqa: ANN001, ANN002, ANN003
        self.sent.append(text)

    def warning(self, text, *a, **k):  # noqa: ANN001, ANN002, ANN003
        self.warnings.append(text)

    def critical(self, text, *a, **k):  # noqa: ANN001, ANN002, ANN003
        self.criticals.append(text)


def _open(o, ticker="AAPL", trail=2.0, max_days=None, direction=Direction.LONG):  # noqa: ANN001
    sig = make_signal(ticker=ticker, direction=direction)
    sig = dataclasses.replace(sig, trail_atr=trail, max_holding_days=max_days)
    outcome = o.paper.open_position(signal=sig, decision=_decision(sig, o.config), epic=ticker)
    assert outcome.is_filled
    return o.paper.state.positions[ticker]


# ---------------------------------------------------------------------------
# Takip stopu
# ---------------------------------------------------------------------------
class TestTrailingStopMaintenance:
    def _ctx_at(self, price, atr=2.0):  # noqa: ANN001
        c = _ctx()
        return dataclasses.replace(
            c, reference_price=price, decision=pd.Series({"atr_14": atr}),
        )

    def test_no_positions_never_builds_context(self, orch, monkeypatch):
        monkeypatch.setattr(orch, "_build_context", lambda *a: pytest.fail("not expected"))
        orch._maintain_trailing_stops(NOW)

    def test_advances_stop_at_broker_then_locally(self, orch, monkeypatch):
        pos = _open(orch)
        old_stop = pos.stop
        monkeypatch.setattr(orch, "_build_context", lambda t, n: self._ctx_at(120.0))
        before = REGISTRY.counter("trailing_stop_updates")
        orch._maintain_trailing_stops(NOW)
        assert pos.stop == pytest.approx(120.0 - 2.0 * 2.0)
        assert pos.stop > old_stop
        broker_pos = orch.broker.get_positions()[0]
        assert broker_pos.stop_price == pytest.approx(pos.stop)
        assert REGISTRY.counter("trailing_stop_updates") == before + 1

    def test_stop_never_moves_backwards(self, orch, monkeypatch):
        pos = _open(orch)
        pos.stop = 118.0
        monkeypatch.setattr(orch, "_build_context", lambda t, n: self._ctx_at(110.0))
        orch._maintain_trailing_stops(NOW)
        assert pos.stop == 118.0
        assert orch.broker.stop_updates == 0

    def test_position_without_trail_is_left_alone(self, orch, monkeypatch):
        pos = _open(orch, trail=None)
        stop = pos.stop
        monkeypatch.setattr(orch, "_build_context", lambda *a: pytest.fail("not expected"))
        orch._maintain_trailing_stops(NOW)
        assert pos.stop == stop

    @pytest.mark.parametrize("ctx_factory", [
        lambda s: None,
        lambda s: s._ctx_at(120.0, atr=0.0),
        lambda s: s._ctx_at(0.0),
    ])
    def test_missing_or_degenerate_context_skips(self, orch, monkeypatch, ctx_factory):
        pos = _open(orch)
        stop = pos.stop
        monkeypatch.setattr(orch, "_build_context", lambda t, n: ctx_factory(self))
        orch._maintain_trailing_stops(NOW)
        assert pos.stop == stop
        assert orch.broker.stop_updates == 0

    def test_missing_deal_id_skips_without_local_change(self, orch, monkeypatch):
        pos = _open(orch)
        pos.broker_deal_id = None
        stop = pos.stop
        monkeypatch.setattr(orch, "_build_context", lambda t, n: self._ctx_at(120.0))
        orch._maintain_trailing_stops(NOW)
        assert pos.stop == stop and orch.broker.stop_updates == 0

    def test_broker_exception_alerts_and_keeps_old_stop(self, orch, monkeypatch):
        pos = _open(orch)
        stop = pos.stop
        orch.notifier = _Notifier()
        monkeypatch.setattr(orch, "_build_context", lambda t, n: self._ctx_at(120.0))

        def boom(deal_id, price):  # noqa: ANN001
            raise BrokerError("down")

        monkeypatch.setattr(orch.broker, "update_stop", boom)
        orch._maintain_trailing_stops(NOW)
        assert pos.stop == stop
        assert len(orch.notifier.criticals) == 1

    def test_rejected_stop_is_remembered_and_not_retried_nearby(self, orch, monkeypatch):
        pos = _open(orch)
        stop = pos.stop
        orch.notifier = _Notifier()
        calls = []
        monkeypatch.setattr(orch.broker, "update_stop", lambda d, p: calls.append(p) or False)
        monkeypatch.setattr(orch, "_build_context", lambda t, n: self._ctx_at(120.0))
        orch._maintain_trailing_stops(NOW)
        assert pos.stop == stop
        assert orch._rejected_stops["AAPL"] == pytest.approx(116.0)
        assert len(orch.notifier.warnings) == 1

        # Ayni (yakin) deger tekrar sorulmaz.
        orch._maintain_trailing_stops(NOW)
        assert len(calls) == 1

        # Anlamli ilerleme (> %10 ATR) yeniden denetir.
        monkeypatch.setattr(orch, "_build_context", lambda t, n: self._ctx_at(125.0))
        orch._maintain_trailing_stops(NOW)
        assert len(calls) == 2

    def test_accepted_stop_clears_rejection_memory(self, orch, monkeypatch):
        _open(orch)
        orch._rejected_stops["AAPL"] = 90.0
        monkeypatch.setattr(orch, "_build_context", lambda t, n: self._ctx_at(120.0))
        orch._maintain_trailing_stops(NOW)
        assert "AAPL" not in orch._rejected_stops

    def test_trailed_stop_formula_long_and_short(self):
        long_pos = SimpleNamespace(stop=100.0)
        long_sig = SimpleNamespace(direction=Direction.LONG, trail_atr=2.0)
        assert Orchestrator._trailed_stop(long_pos, long_sig, 110.0, 2.0) == 106.0
        assert Orchestrator._trailed_stop(long_pos, long_sig, 101.0, 2.0) is None

        short_sig = SimpleNamespace(direction=Direction.SHORT, trail_atr=2.0)
        short_pos = SimpleNamespace(stop=110.0)
        assert Orchestrator._trailed_stop(short_pos, short_sig, 100.0, 2.0) == 104.0
        assert Orchestrator._trailed_stop(short_pos, short_sig, 109.0, 2.0) is None
        # Stop yoksa (<=0) ilk aday dogrudan kabul edilir.
        assert Orchestrator._trailed_stop(SimpleNamespace(stop=0.0), short_sig, 100.0, 2.0) == 104.0


# ---------------------------------------------------------------------------
# Sure cikisi
# ---------------------------------------------------------------------------
class TestTimeExits:
    def test_expired_position_is_closed_and_counted(self, orch):
        pos = _open(orch, max_days=5)
        pos.entry_ts = NOW - timedelta(days=6)
        before = REGISTRY.counter("time_exits")
        orch._close_expired_positions(NOW)
        assert "AAPL" not in orch.paper.state.positions
        assert REGISTRY.counter("time_exits") == before + 1

    def test_unexpired_or_unlimited_positions_are_untouched(self, orch):
        a = _open(orch, "AAPL", max_days=5)
        a.entry_ts = NOW - timedelta(days=1)
        b = _open(orch, "XOM", max_days=None)
        b.entry_ts = NOW - timedelta(days=400)
        orch._close_expired_positions(NOW)
        assert set(orch.paper.state.positions) == {"AAPL", "XOM"}

    def test_failed_close_alerts_once_then_backs_off(self, orch, monkeypatch):
        pos = _open(orch, max_days=5)
        pos.entry_ts = NOW - timedelta(days=6)
        orch.notifier = _Notifier()
        attempts = []

        def boom(ticker, reason="manual", **k):  # noqa: ANN001, ANN003
            attempts.append(ticker)
            raise BrokerError("market closed")

        monkeypatch.setattr(orch.paper, "close_position", boom)
        orch._close_expired_positions(NOW)
        orch._close_expired_positions(NOW + timedelta(seconds=60))  # geri cekilme
        assert len(attempts) == 1
        assert len(orch.notifier.criticals) == 1
        assert "AAPL" in orch._time_exit_failed

        # 15 dk sonra yeniden dener; alarm 6 saat dolmadan tekrarlanmaz.
        orch._close_expired_positions(NOW + timedelta(seconds=1000))
        assert len(attempts) == 2
        assert len(orch.notifier.criticals) == 1

    def test_failure_memory_is_dropped_when_position_disappears(self, orch):
        orch._time_exit_failed["GONE"] = NOW
        orch._time_exit_alerted["GONE"] = NOW
        orch._close_expired_positions(NOW)
        assert "GONE" not in orch._time_exit_failed
        assert "GONE" not in orch._time_exit_alerted


# ---------------------------------------------------------------------------
# Mutabakat / sahiplenme
# ---------------------------------------------------------------------------
class TestReconcile:
    def test_clean_reconcile_stamps_time_and_keeps_trading_allowed(self, orch):
        orch._reconcile()
        assert orch.state.last_reconcile_at is not None
        assert not orch.kill.is_engaged

    def test_ghost_position_is_reported_as_mismatch(self, orch):
        orch.broker.inject_ghost_position(BrokerPosition(
            broker_deal_id="G1", epic="XOM", ticker="XOM", direction=Direction.LONG,
            size=1.0, entry_price=100.0, stop_price=95.0, take_profit=110.0,
        ))
        before = REGISTRY.counter("reconcile_mismatches")
        orch._reconcile()
        assert REGISTRY.counter("reconcile_mismatches") > before
        assert orch.paper.state.positions == {}  # brokere uydurulur, yerelde uydurma yok

    def test_bracket_fill_closes_local_book_without_touching_broker(self, orch, monkeypatch):
        pos = _open(orch)
        deal = pos.broker_deal_id
        # Broker tarafinda pozisyon kapandi (stop/hedef doldu).
        orch.broker._positions.pop(deal)
        monkeypatch.setattr(orch, "_realized_exit_price", lambda p: (97.0, "test"))
        close_calls = []
        monkeypatch.setattr(orch.broker, "close_position", lambda *a, **k: close_calls.append(a))
        before = REGISTRY.counter("reconcile_auto_closed")
        orch._reconcile()
        assert "AAPL" not in orch.paper.state.positions
        assert close_calls == []
        assert REGISTRY.counter("reconcile_auto_closed") == before + 1

    def test_size_mismatch_syncs_local_to_broker_size(self, orch):
        pos = _open(orch)
        deal = pos.broker_deal_id
        bp = orch.broker._positions[deal]
        orch.broker._positions[deal] = dataclasses.replace(bp, size=pos.size / 2)
        before = REGISTRY.counter("reconcile_size_synced")
        orch._reconcile()
        assert pos.size == pytest.approx(bp.size / 2)
        assert REGISTRY.counter("reconcile_size_synced") == before + 1

    def test_corrections_ignore_non_correctable_and_unknown_deals(self, orch):
        from src.execution.reconciler import Discrepancy, DiscrepancyKind

        pos = _open(orch)
        size = pos.size
        discs = [
            Discrepancy(DiscrepancyKind.MISSING_POSITION, pos.broker_deal_id,
                        "l", None, "m", auto_correctable=False),
            Discrepancy(DiscrepancyKind.MISSING_POSITION, "unknown-deal",
                        "l", None, "m", auto_correctable=True),
            Discrepancy(DiscrepancyKind.SIZE_MISMATCH, pos.broker_deal_id,
                        "l", "b", "m", auto_correctable=True),  # broker pozisyonu listede yok
        ]
        assert orch._apply_reconcile_corrections(discs, []) == []
        assert orch.paper.state.positions["AAPL"].size == size

    def test_account_currency_is_learned_once(self, orch, monkeypatch):
        orch.notifier = _Notifier()
        monkeypatch.setattr(
            orch.broker, "get_account", lambda: SimpleNamespace(currency="chf"),
        )
        orch._refresh_account_currency()
        assert orch.fx.account_currency == "CHF"
        assert orch._currency_known is True
        assert len(orch.notifier.sent) == 1
        monkeypatch.setattr(
            orch.broker, "get_account", lambda: pytest.fail("must not re-ask"),
        )
        orch._refresh_account_currency()

    def test_account_currency_failure_is_tolerated(self, orch, monkeypatch):
        def boom():
            raise BrokerError("x")

        monkeypatch.setattr(orch.broker, "get_account", boom)
        orch._refresh_account_currency()
        assert not getattr(orch, "_currency_known", False)
        monkeypatch.setattr(orch.broker, "get_account", lambda: SimpleNamespace(currency=""))
        orch._refresh_account_currency()
        assert not getattr(orch, "_currency_known", False)


class TestRealizedExitPrice:
    def _pos(self, orch):  # noqa: ANN001
        return _open(orch)

    def test_falls_back_to_entry_when_nothing_is_known(self, orch, monkeypatch):
        pos = self._pos(orch)
        monkeypatch.setattr(orch.broker, "get_closed_trade", lambda d: None, raising=False)
        price, source = orch._realized_exit_price(pos)
        assert price == pos.entry_price
        assert "bilinmiyor" in source

    def test_broker_realized_pnl_implies_exit_price(self, orch, monkeypatch):
        pos = self._pos(orch)
        trade = SimpleNamespace(pnl_account_ccy=10.0, currency="USD")
        monkeypatch.setattr(orch.broker, "get_closed_trade", lambda d: trade, raising=False)
        price, _ = orch._realized_exit_price(pos)
        assert price == pytest.approx(pos.entry_price + 10.0 / pos.size)

    def test_foreign_account_currency_is_not_converted(self, orch, monkeypatch):
        pos = self._pos(orch)
        trade = SimpleNamespace(pnl_account_ccy=10.0, currency="CHF")
        monkeypatch.setattr(orch.broker, "get_closed_trade", lambda d: trade, raising=False)
        price, source = orch._realized_exit_price(pos)
        assert price == pos.entry_price and "bilinmiyor" in source
        assert orch._instrument_fx_rate("CHF") is None

    def test_broker_history_error_falls_through(self, orch, monkeypatch):
        pos = self._pos(orch)

        def boom(d):  # noqa: ANN001
            raise BrokerError("history down")

        monkeypatch.setattr(orch.broker, "get_closed_trade", boom, raising=False)
        price, _ = orch._realized_exit_price(pos)
        assert price == pos.entry_price

    def test_live_quote_midpoint_is_second_choice(self, orch, monkeypatch):
        pos = self._pos(orch)
        monkeypatch.setattr(orch.broker, "get_closed_trade", lambda d: None, raising=False)
        quote = SimpleNamespace(bid=103.0, ask=105.0)
        orch.stream = SimpleNamespace(cache=SimpleNamespace(get=lambda epic: quote))
        monkeypatch.setattr(orch.instruments, "get", lambda t: SimpleNamespace(epic="AAPL"))
        price, source = orch._realized_exit_price(pos)
        assert price == 104.0 and "kotasyon" in source


class TestClassifyClosedTrade:
    def test_no_trade_store_is_a_noop(self, orch):
        pos = _open(orch)
        orch.trade_store = None
        orch._classify_closed_trade(pos, SimpleNamespace())

    def test_classification_errors_never_break_the_close(self, orch):
        pos = _open(orch)
        orch.trade_store = SimpleNamespace(
            record_classification=lambda *a: pytest.fail("not reached"),
        )
        # `record` taksonomi girdisine uygun degil -> istisna yutulur.
        orch._classify_closed_trade(pos, object())


# ---------------------------------------------------------------------------
# Veri kitaplari (tmp_path uzerinden; gercek data/ okunmaz)
# ---------------------------------------------------------------------------
@pytest.fixture
def fake_root(tmp_path, monkeypatch):
    """`Path(__file__).parents[1]` tmp_path'e isaret etsin."""
    (tmp_path / "src").mkdir()
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(orch_mod, "__file__", str(tmp_path / "src" / "orchestrator.py"))
    # Tarihler test ile kod arasinda UTC gece yarisini asmasin.
    monkeypatch.setattr(orch_mod, "now_utc", lambda: NOW)
    return tmp_path


def _insider_row(ticker="AAPL", insider="Jane", title="Chief Executive Officer",
                 value=100_000.0, days_ago=1):  # noqa: ANN001
    filed = (orch_mod.now_utc().date() - timedelta(days=days_ago)).isoformat()
    return {
        "ticker": ticker, "insider": insider, "title": title, "value_usd": value,
        "price": 50.0, "shares": value / 50.0, "filed_date": filed,
    }


class TestInsiderBook:
    def _strat(self, orch):  # noqa: ANN001
        orch.strategies = [SimpleNamespace(
            name="insider_cluster",
            params=SimpleNamespace(min_value_usd=25_000.0, max_days_since_filing=5),
        )]

    def test_missing_file_yields_none_and_is_cached(self, orch, fake_root):
        assert orch._insider_book() is None
        assert orch._insider is False
        assert orch._insider_book() is None  # onbellekten

    def test_book_counts_only_recent_ceo_buys_above_threshold(self, orch, fake_root):
        self._strat(orch)
        rows = [
            _insider_row("AAPL", "Jane", days_ago=1),
            _insider_row("AAPL", "Joe", title="President", days_ago=2),
            _insider_row("XOM", "Sam", title="Chief Financial Officer"),   # CEO degil
            _insider_row("JNJ", "Al", value=1_000.0),                     # esik alti
            _insider_row("CAT", "Bo", days_ago=30),                       # tazelik disi
            {"ticker": "BAD", "title": "CEO", "value_usd": 1e15,          # makul degil
             "price": 1.0, "shares": 1.0, "filed_date": "2026-01-01", "insider": "x"},
        ]
        (fake_root / "data" / "insider_buys.json").write_text(json.dumps(rows))
        book = orch._insider_book()
        assert book == {"AAPL": (2, 1)}

    def test_book_is_recomputed_when_the_file_changes(self, orch, fake_root):
        import os

        self._strat(orch)
        path = fake_root / "data" / "insider_buys.json"
        path.write_text(json.dumps([_insider_row("AAPL")]))
        assert set(orch._insider_book()) == {"AAPL"}
        path.write_text(json.dumps([_insider_row("XOM")]))
        st = path.stat()
        os.utime(path, (st.st_atime, st.st_mtime + 10))
        assert set(orch._insider_book()) == {"XOM"}

    def test_without_the_strategy_there_is_no_book(self, orch, fake_root):
        orch.strategies = []
        (fake_root / "data" / "insider_buys.json").write_text(json.dumps([_insider_row()]))
        assert orch._insider_book() is None

    def test_corrupt_file_is_swallowed(self, orch, fake_root):
        self._strat(orch)
        (fake_root / "data" / "insider_buys.json").write_text("{not json")
        assert orch._insider_book() is None

    def test_extras_carry_insider_fields_for_the_ticker(self, orch, fake_root, monkeypatch):
        monkeypatch.setattr(orch, "_surprise_book", lambda: None)
        monkeypatch.setattr(orch, "_insider_book", lambda: {"AAPL": (3, 2)})
        extras = orch._context_extras("AAPL", NOW)
        assert extras == {"insider_buyers": 3, "insider_days_since_filing": 2}
        assert orch._context_extras("XOM", NOW) == {}


class TestSurpriseBook:
    def test_missing_file_disables_book(self, orch, fake_root):
        assert orch._surprise_book() is None
        assert orch._surprises is False

    def test_loaded_book_is_cached(self, orch, fake_root, monkeypatch):
        (fake_root / "data" / "earnings_surprises.json").write_text("[]")
        calls = []
        book = SimpleNamespace(stats=lambda: {"surprizler": 3})

        def loader(path):  # noqa: ANN001
            calls.append(path)
            return book

        monkeypatch.setattr("src.data.fundamentals.load_surprise_book", loader)
        assert orch._surprise_book() is book
        assert orch._surprise_book() is book
        assert len(calls) == 1

    def test_loader_failure_disables_book(self, orch, fake_root, monkeypatch):
        (fake_root / "data" / "earnings_surprises.json").write_text("[]")

        def boom(path):  # noqa: ANN001
            raise ValueError("bad")

        monkeypatch.setattr("src.data.fundamentals.load_surprise_book", boom)
        assert orch._surprise_book() is None
        assert orch._surprises is False

    def test_extras_use_the_closest_filing_within_the_window(self, orch, monkeypatch):
        offsets = []

        def nearest(ticker, day, window_days):  # noqa: ANN001
            offsets.append((NOW.date() - day).days)
            return SimpleNamespace(sue=4.5) if (NOW.date() - day).days == 2 else None

        orch._max_days_since_filing = 5
        monkeypatch.setattr(orch, "_surprise_book", lambda: SimpleNamespace(nearest=nearest))
        monkeypatch.setattr(orch, "_insider_book", lambda: None)
        extras = orch._context_extras("AAPL", NOW)
        assert extras == {"sue": 4.5, "days_since_filing": 2}
        assert offsets == [0, 1, 2]  # ilk eslesmede durur


class TestEventCalendar:
    def test_missing_file_marks_the_day_checked(self, orch, fake_root):
        orch._earnings_cal_day = None
        orch._load_event_calendar()
        assert orch._earnings_cal_day == orch_mod.now_utc().date()

    def test_loads_events_once_per_day(self, orch, fake_root, monkeypatch):
        orch._earnings_cal_day = None
        soon = (orch_mod.now_utc().date() + timedelta(days=2)).isoformat()
        (fake_root / "data" / "earnings_calendar.json").write_text(
            json.dumps({"AAPL": soon, "XOM": "not-a-date"})
        )
        added = []
        monkeypatch.setattr(orch.calendar, "add_events", lambda ev: added.extend(ev))
        monkeypatch.setattr(orch.calendar, "clear_events", lambda: None)
        orch._load_event_calendar()
        assert [(e.ticker, e.kind) for e in added] == [("AAPL", "earnings")]
        assert added[0].at_utc.hour == 20  # kapanistan sonra
        orch._load_event_calendar()  # ayni gun: tekrar yuklenmez
        assert len(added) == 1

    def test_bad_file_does_not_raise(self, orch, fake_root):
        orch._earnings_cal_day = None
        (fake_root / "data" / "earnings_calendar.json").write_text("[1, 2")
        orch._load_event_calendar()
        assert orch._earnings_cal_day == orch_mod.now_utc().date()


# ---------------------------------------------------------------------------
# Durum, raporlar, flatten, kill, nabiz
# ---------------------------------------------------------------------------
class TestStatusAndReports:
    def test_status_reflects_runtime_state(self, orch):
        _open(orch)
        orch.state.last_error = "boom"
        orch._running = True
        st = orch.status()
        assert st.environment == orch.config.environment.value
        assert st.broker == "mock"
        assert st.is_running is True
        assert st.open_positions == 1
        assert st.last_error == "boom"
        assert st.kill_switch_engaged is False
        assert st.feed_age_seconds is None  # nabiz atmadi -> bilinmiyor, sifir degil

    def test_status_shows_kill_switch(self, orch):
        orch.kill.manual()
        assert orch.status().kill_switch_engaged is True

    def test_feed_age_uses_scan_heartbeat_without_stream(self, orch):
        orch.feed.beat(orch_mod.now_utc())
        age = orch._feed_age_seconds()
        assert age is not None and age >= 0

    def test_feed_age_prefers_stream_heartbeat(self, orch):
        orch.stream = SimpleNamespace(
            heartbeat=SimpleNamespace(last_message_at=None), silence_seconds=lambda: 7.0,
        )
        assert orch._feed_age_seconds() is None
        orch.stream.heartbeat.last_message_at = NOW
        assert orch._feed_age_seconds() == 7.0

    def test_quote_age_semantics(self, orch):
        assert orch._quote_age("AAPL", NOW) is None  # akis yok -> kapi uygulanmaz
        orch.stream = SimpleNamespace(cache=SimpleNamespace(age_seconds=lambda e, n: None))
        assert orch._quote_age("AAPL", NOW) == float("inf")  # bilmiyorum != taze
        orch.stream = SimpleNamespace(cache=SimpleNamespace(age_seconds=lambda e, n: 3.5))
        assert orch._quote_age("AAPL", NOW) == 3.5

    def test_reports_cover_all_sections(self, orch):
        _open(orch)
        reports = orch.reports()
        assert set(reports) == {"durum", "pozisyonlar", "pnl", "maliyet", "kalibrasyon"}
        assert all(isinstance(v, str) and v for v in reports.values())
        assert "AAPL" in reports["pozisyonlar"]

    def test_position_dicts_expose_rationale(self, orch):
        _open(orch)
        (row,) = orch._position_dicts()
        assert row["ticker"] == "AAPL" and row["direction"] == "long"
        assert row["neden_calismali"] and row["neden_yanilmis_olurum"]
        assert row["stop"] < row["entry_price"] < row["target"]


class TestFlattenAndKill:
    def test_flatten_closes_broker_and_local_book(self, orch):
        _open(orch, "AAPL")
        _open(orch, "XOM")
        msg = orch._flatten()
        assert orch.broker.get_positions() == []
        assert orch.paper.state.positions == {}
        assert msg.startswith("2 pozisyon")

    def test_flatten_reports_unclosed_positions(self, orch, monkeypatch):
        _open(orch)
        monkeypatch.setattr(
            orch.orders, "flatten_all",
            lambda: [OrderResult("r", OrderStatus.REJECTED, reject_reason="closed")],
        )
        msg = orch._flatten()
        assert msg.startswith("0 pozisyon")
        assert "1 pozisyon kapatilamadi" in msg

    def test_flatten_survives_local_close_failure(self, orch, monkeypatch):
        _open(orch)

        def boom(*a, **k):  # noqa: ANN002, ANN003
            raise RuntimeError("local close failed")

        monkeypatch.setattr(orch.paper, "close_position", boom)
        assert "pozisyon" in orch._flatten()

    def test_kill_cancels_working_orders_and_closes_positions(self, orch, monkeypatch):
        _open(orch)
        cancelled = []
        monkeypatch.setattr(
            orch.broker, "get_working_orders",
            lambda: [SimpleNamespace(broker_order_id="O1")],
        )
        monkeypatch.setattr(orch.broker, "cancel_order", lambda i: cancelled.append(i))
        orch.notifier = _Notifier()
        orch.kill.manual()
        assert cancelled == ["O1"]
        assert orch.broker.get_positions() == []
        assert len(orch.notifier.criticals) == 1  # yalnizca kill bildirimi

    def test_kill_cleanup_failure_demands_manual_check(self, orch, monkeypatch):
        orch.notifier = _Notifier()

        def boom():
            raise BrokerError("down")

        monkeypatch.setattr(orch.broker, "get_working_orders", boom)
        orch.kill.manual()
        assert orch.kill.is_engaged
        assert len(orch.notifier.criticals) == 2  # kill bildirimi + temizlik hatasi


class TestHeartbeatAndShutdown:
    def test_heartbeat_writes_a_timestamp(self, orch):
        orch._write_heartbeat()
        assert float(orch_mod.HEARTBEAT_FILE.read_text()) > 0

    def test_heartbeat_io_error_is_swallowed(self, orch, monkeypatch, tmp_path):
        blocker = tmp_path / "file"
        blocker.write_text("x")
        monkeypatch.setattr(orch_mod, "HEARTBEAT_FILE", blocker / "hb")
        orch._write_heartbeat()  # OSError yutulur

    def test_shutdown_stops_stream_before_broker_and_notifies(self, orch):
        order = []
        orch.stream_client = SimpleNamespace(stop=lambda: order.append("stream"))
        orch.broker.disconnect = lambda: order.append("broker")
        orch.notifier = _Notifier()
        orch._running = True
        orch.shutdown()
        assert order == ["stream", "broker"]
        assert orch._running is False
        assert orch.notifier.sent == ["Ruki durdu."]

    def test_shutdown_tolerates_failing_components(self, orch):
        def boom():
            raise RuntimeError("x")

        orch.stream_client = SimpleNamespace(stop=boom)
        orch.broker.disconnect = boom
        orch.shutdown()
        assert orch._running is False

    def test_signal_handler_requests_graceful_stop(self, orch, monkeypatch):
        import signal as sig_mod

        handlers = {}
        monkeypatch.setattr(sig_mod, "signal", lambda s, h: handlers.__setitem__(s, h))
        orch._running = True
        orch._install_signal_handlers()
        assert sig_mod.SIGTERM in handlers and sig_mod.SIGINT in handlers
        handlers[sig_mod.SIGTERM](sig_mod.SIGTERM, None)
        assert orch._running is False

    def test_signal_install_outside_main_thread_is_tolerated(self, orch, monkeypatch):
        import signal as sig_mod

        def boom(s, h):  # noqa: ANN001
            raise ValueError("not main thread")

        monkeypatch.setattr(sig_mod, "signal", boom)
        orch._install_signal_handlers()


# ---------------------------------------------------------------------------
# Ana dongu: run / _run_one_tick / _tick
# ---------------------------------------------------------------------------
class TestRunLoop:
    def _quiet(self, o, monkeypatch, sleeps):  # noqa: ANN001
        monkeypatch.setattr(
            orch_mod, "time",
            SimpleNamespace(sleep=lambda s: sleeps.append(s), time=lambda: 0.0),
        )
        monkeypatch.setattr(o, "_install_signal_handlers", lambda: None)
        monkeypatch.setattr(o, "_recover_positions", lambda: None)

    def test_runs_max_iterations_then_shuts_down(self, orch, monkeypatch):
        sleeps, ticks = [], []
        self._quiet(orch, monkeypatch, sleeps)
        monkeypatch.setattr(orch, "_run_one_tick", lambda: ticks.append(1))
        orch.notifier = _Notifier()
        orch.stream_client = SimpleNamespace(start=lambda: ticks.append("stream"), stop=lambda: None)
        orch.run(max_iterations=3, tick_seconds=7.0)
        assert ticks == ["stream", 1, 1, 1]
        assert sleeps == [7.0, 7.0]  # son turdan sonra uyunmaz
        assert orch._running is False
        assert len(orch.notifier.sent) == 2  # baslangic + kapanis

    def test_stops_when_running_flag_cleared(self, orch, monkeypatch):
        sleeps, ticks = [], []
        self._quiet(orch, monkeypatch, sleeps)

        def tick():
            ticks.append(1)
            orch._running = False

        monkeypatch.setattr(orch, "_run_one_tick", tick)
        orch.run(max_iterations=None)
        assert len(ticks) == 1

    def test_keyboard_interrupt_still_shuts_down(self, orch, monkeypatch):
        self._quiet(orch, monkeypatch, [])
        shut = []
        monkeypatch.setattr(orch, "shutdown", lambda: shut.append(1))

        def tick():
            raise KeyboardInterrupt

        monkeypatch.setattr(orch, "_run_one_tick", tick)
        orch.run(max_iterations=5)
        assert shut == [1]

    def test_recovery_runs_before_first_tick(self, orch, monkeypatch):
        sleeps, order = [], []
        self._quiet(orch, monkeypatch, sleeps)
        monkeypatch.setattr(orch, "_recover_positions", lambda: order.append("recover"))
        monkeypatch.setattr(orch, "_run_one_tick", lambda: order.append("tick"))
        orch.run(max_iterations=1)
        assert order == ["recover", "tick"]


class TestRunOneTick:
    def _raise(self, o, monkeypatch, exc):  # noqa: ANN001
        def tick():
            raise exc

        monkeypatch.setattr(o, "_tick", tick)

    def test_transient_error_is_counted_not_fatal(self, orch, monkeypatch):
        self._raise(orch, monkeypatch, ConnectionError("reset"))
        before = REGISTRY.counter("transient_errors")
        orch._run_one_tick()
        assert orch._consecutive_errors == 1
        assert orch.state.last_error.startswith("ConnectionError")
        assert REGISTRY.counter("transient_errors") == before + 1
        assert not orch.kill.is_engaged

    def test_persistent_transient_errors_engage_kill_switch(self, orch, monkeypatch):
        orch.notifier = _Notifier()
        self._raise(orch, monkeypatch, TimeoutError("slow"))
        for _ in range(orch_mod.MAX_CONSECUTIVE_ERRORS - 1):
            orch._run_one_tick()
        assert not orch.kill.is_engaged
        orch._run_one_tick()
        assert orch.kill.is_engaged
        assert len(orch.notifier.criticals) == 2  # dongu alarmi + kill bildirimi

    def test_success_resets_error_streak(self, orch, monkeypatch):
        orch._consecutive_errors = 5
        monkeypatch.setattr(orch, "_tick", lambda: None)
        orch._run_one_tick()
        assert orch._consecutive_errors == 0

    def test_fatal_error_engages_kill_switch_immediately(self, orch, monkeypatch):
        orch.notifier = _Notifier()
        self._raise(orch, monkeypatch, ValueError("logic bug"))
        orch._run_one_tick()
        assert orch.kill.is_engaged
        assert orch.state.last_error == "logic bug"
        assert len(orch.notifier.criticals) >= 1


class TestTick:
    def _stub_steps(self, o, monkeypatch, log):  # noqa: ANN001
        monkeypatch.setattr(orch_mod, "now_utc", lambda: NOW)
        for name in ("_load_event_calendar", "_reconcile", "_maintain_trailing_stops",
                     "_close_expired_positions", "_evaluate_candidates", "_scan"):
            monkeypatch.setattr(o, name, lambda *a, _n=name: log.append(_n))

    def test_full_order_in_open_market(self, orch, monkeypatch):
        log = []
        self._stub_steps(orch, monkeypatch, log)
        orch._tick()
        assert log == [
            "_load_event_calendar", "_reconcile", "_scan",
            "_maintain_trailing_stops", "_close_expired_positions", "_evaluate_candidates",
        ]

    def test_reconcile_and_scan_are_interval_gated(self, orch, monkeypatch):
        log = []
        self._stub_steps(orch, monkeypatch, log)
        orch._tick()
        log.clear()
        orch.state.last_reconcile_at = NOW
        orch.state.last_scan_at = NOW
        orch._was_tradeable = True
        orch._tick()
        assert "_reconcile" not in log and "_scan" not in log
        assert "_evaluate_candidates" in log

    def test_kill_switch_stops_after_reconcile(self, orch, monkeypatch):
        log = []
        self._stub_steps(orch, monkeypatch, log)
        orch.kill.manual()
        orch._tick()
        assert log == ["_load_event_calendar", "_reconcile"]

    def test_closed_market_scans_but_never_trades(self, orch, monkeypatch):
        log = []
        self._stub_steps(orch, monkeypatch, log)
        monkeypatch.setattr(orch_mod, "now_utc", lambda: NOW + timedelta(hours=10))
        monkeypatch.setattr(orch.calendar, "is_open", lambda ts=None: False)
        orch._tick()
        assert "_scan" in log
        assert "_evaluate_candidates" not in log
        assert "_maintain_trailing_stops" not in log

    def test_account_breach_is_counted(self, orch, monkeypatch):
        log = []
        self._stub_steps(orch, monkeypatch, log)
        monkeypatch.setattr(orch.risk, "check_account_health", lambda p: ["dd", "loss"])
        before = REGISTRY.counter("account_breaches")
        orch._tick()
        assert REGISTRY.counter("account_breaches") == before + 2

    def test_tick_beats_watchdog_and_heartbeat(self, orch, monkeypatch):
        log = []
        self._stub_steps(orch, monkeypatch, log)
        beats = []
        monkeypatch.setattr(orch.watchdog, "beat", lambda: beats.append(1))
        orch._tick()
        assert beats == [1]
        assert orch_mod.HEARTBEAT_FILE.exists()

    def test_blackout_follows_session_edges(self, orch):
        assert orch._in_session_blackout(NOW) is False
        open_dt = orch.calendar.session_for(NOW).open_utc
        assert orch._in_session_blackout(open_dt + timedelta(minutes=1)) is True
        # Seans disi -> karartma sayilir (islem penceresi acik degil).
        night = datetime(2026, 3, 3, 3, 0, tzinfo=UTC)
        assert orch._in_session_blackout(night) is True


# ---------------------------------------------------------------------------
# Tarama, baglam, kurulum
# ---------------------------------------------------------------------------
class TestScan:
    def _fake_scanner(self, captured):  # noqa: ANN001
        def scan(contexts, open_positions, strategy_interest):  # noqa: ANN001
            captured.update(
                contexts=set(contexts), open=set(open_positions), interest=set(strategy_interest),
            )
            return [SimpleNamespace(ticker=t, score=1.0, sector="s", context=c)
                    for t, c in contexts.items()]

        return SimpleNamespace(scan=scan, summary=lambda c, n: "ok")

    def test_scan_builds_candidates_and_pins_strategy_interest(self, orch, monkeypatch):
        orch.universe = SimpleNamespace(tickers=["AAPL", "XOM", "JNJ"])
        captured = {}
        orch.scanner = self._fake_scanner(captured)
        monkeypatch.setattr(orch, "_build_context", lambda t, n: _ctx(t) if t != "JNJ" else None)
        orch.strategies = [_Strat(make_signal())]
        before = REGISTRY.counter("scans")
        orch._scan(NOW)
        assert orch.state.last_scan_at == NOW
        assert REGISTRY.counter("scans") == before + 1
        assert captured["contexts"] == {"AAPL", "XOM"}
        assert captured["interest"] == {"AAPL", "XOM"}
        assert [c.ticker for c in orch.state.candidates] == ["AAPL", "XOM"]

    def test_known_untradable_symbols_are_dropped(self, orch, monkeypatch):
        orch.universe = SimpleNamespace(tickers=["AAPL", "XOM"])
        captured = {}
        orch.scanner = self._fake_scanner(captured)
        monkeypatch.setattr(orch, "_build_context", lambda t, n: _ctx(t))
        orch.instruments._untradable = {"XOM"}
        orch.strategies = []
        orch._scan(NOW)
        assert captured["contexts"] == {"AAPL"}

    def test_crashing_strategy_does_not_abort_interest(self, orch):
        orch.strategies = [_Strat(boom=True), _Strat(make_signal())]
        assert orch._strategy_interest({"AAPL": _ctx()}) == {"AAPL"}

    def test_watchlist_sync_pins_open_positions(self, orch, monkeypatch):
        _open(orch, "AAPL")
        recorded = {}
        orch.stream_client = SimpleNamespace(
            set_watchlist=lambda epics, pinned: recorded.update(epics=epics, pinned=pinned),
        )
        monkeypatch.setattr(orch.instruments, "epic_for", lambda t: f"E_{t}")
        orch.state.candidates = [Candidate("XOM", 1.0, None, None)]
        orch._sync_stream_watchlist()
        assert recorded == {"epics": ["E_XOM"], "pinned": {"E_AAPL"}}

    def test_watchlist_sync_without_stream_is_a_noop(self, orch):
        orch.stream_client = None
        orch._sync_stream_watchlist()


class TestBuildContext:
    def _frame(self, rows=230):  # noqa: ANN001
        return pd.DataFrame({"close": [100.0 + i * 0.01 for i in range(rows)]})

    def _patch(self, monkeypatch, frame, row):  # noqa: ANN001
        from contextlib import contextmanager

        @contextmanager
        def scope():
            yield object()

        monkeypatch.setattr("src.db.session.session_scope", scope)
        monkeypatch.setattr(orch_mod, "load_candles", lambda s, t, tf: frame)
        monkeypatch.setattr(orch_mod, "decision_frame", lambda f: pd.DataFrame([row]))

    def test_builds_context_with_close_as_reference_price(self, orch, monkeypatch):
        row = {"atr_14": 2.0, "prev_close": 100.0, "adx": 25.0}
        self._patch(monkeypatch, self._frame(), row)
        monkeypatch.setattr(orch, "_context_extras", lambda t, n: {"k": 1})
        ctx = orch._build_context("AAPL", NOW)
        assert ctx.ticker == "AAPL" and ctx.ts == NOW
        assert ctx.reference_price == pytest.approx(self._frame()["close"].iloc[-1])
        assert ctx.extras == {"k": 1}
        assert orch.feed.last_message_at is not None

    def test_short_history_gives_no_context(self, orch, monkeypatch):
        self._patch(monkeypatch, self._frame(100), {"atr_14": 2.0, "prev_close": 1.0})
        assert orch._build_context("AAPL", NOW) is None

    def test_missing_indicators_give_no_context(self, orch, monkeypatch):
        self._patch(monkeypatch, self._frame(), {"atr_14": float("nan"), "prev_close": 1.0})
        assert orch._build_context("AAPL", NOW) is None

    def test_db_failure_gives_no_context(self, orch, monkeypatch):
        def boom(s, t, tf):  # noqa: ANN001
            raise RuntimeError("db down")

        self._patch(monkeypatch, self._frame(), {})
        monkeypatch.setattr(orch_mod, "load_candles", boom)
        assert orch._build_context("AAPL", NOW) is None


class TestReferencePrice:
    def _stream(self, quote):  # noqa: ANN001
        return SimpleNamespace(cache=SimpleNamespace(get_fresh=lambda epic, now: quote))

    def _frame(self):  # noqa: ANN202
        return pd.DataFrame({"close": [99.0, 100.0]})

    def test_without_stream_uses_last_close(self, orch):
        assert orch._reference_price("AAPL", self._frame(), NOW) == 100.0

    def test_fresh_live_quote_midpoint_wins(self, orch, monkeypatch):
        monkeypatch.setattr(orch.instruments, "get", lambda t: SimpleNamespace(epic="AAPL"))
        orch.stream = self._stream(SimpleNamespace(bid=100.4, ask=100.6, ts=NOW))
        assert orch._reference_price("AAPL", self._frame(), NOW) == pytest.approx(100.5)

    def test_stale_or_missing_quote_falls_back_to_close(self, orch, monkeypatch):
        monkeypatch.setattr(orch.instruments, "get", lambda t: SimpleNamespace(epic="AAPL"))
        orch.stream = self._stream(None)
        assert orch._reference_price("AAPL", self._frame(), NOW) == 100.0
        monkeypatch.setattr(orch.instruments, "get", lambda t: None)
        assert orch._reference_price("AAPL", self._frame(), NOW) == 100.0

    def test_outlier_quote_is_rejected(self, orch, monkeypatch):
        monkeypatch.setattr(orch.instruments, "get", lambda t: SimpleNamespace(epic="AAPL"))
        orch.stream = self._stream(SimpleNamespace(bid=199.0, ask=201.0, ts=NOW))
        before = REGISTRY.counter("bozuk_tick")
        assert orch._reference_price("AAPL", self._frame(), NOW) == 100.0
        assert REGISTRY.counter("bozuk_tick") == before + 1


class TestBrokerAndStreamConstruction:
    def test_mock_broker_from_config(self, orch):
        b = orch._build_broker()
        assert isinstance(b, MockBroker)

    def test_capital_com_broker_gets_env_credentials(self, orch, monkeypatch):
        seen = {}

        class FakeCapital:
            def __init__(self, **kw):  # noqa: ANN003
                seen.update(kw)

        monkeypatch.setattr("src.execution.capital_com.CapitalComBroker", FakeCapital)
        monkeypatch.setenv("CAPITAL_API_KEY", "k")
        monkeypatch.setenv("CAPITAL_IDENTIFIER", "i")
        monkeypatch.setenv("CAPITAL_PASSWORD", "p")
        orch.config = orch.config.model_copy(update={
            "capital": orch.config.capital.model_copy(
                update={"broker": orch_mod.BrokerName.CAPITAL_COM},
            ),
        })
        assert isinstance(orch._build_broker(), FakeCapital)
        assert seen["api_key"] == "k" and seen["identifier"] == "i" and seen["password"] == "p"
        assert seen["environment"] is orch.config.environment

    def test_alpaca_broker_gets_environment(self, orch, monkeypatch):
        seen = {}

        class FakeAlpaca:
            def __init__(self, **kw):  # noqa: ANN003
                seen.update(kw)

        monkeypatch.setattr("src.execution.alpaca_broker.AlpacaBroker", FakeAlpaca)
        orch.config = orch.config.model_copy(update={
            "capital": orch.config.capital.model_copy(
                update={"broker": orch_mod.BrokerName.ALPACA},
            ),
        })
        assert isinstance(orch._build_broker(), FakeAlpaca)
        assert seen == {"environment": orch.config.environment}

    def test_unknown_broker_name_is_an_error(self, orch):
        orch.config = SimpleNamespace(capital=SimpleNamespace(broker="nope"))
        with pytest.raises(ValueError, match="desteklenmeyen broker"):
            orch._build_broker()

    def test_mock_broker_has_no_stream(self, orch):
        assert orch._build_stream() == (None, None)
        assert orch.stream is None and orch.stream_client is None

    def test_stream_built_when_broker_has_a_session(self, orch):
        orch.broker = SimpleNamespace(stream_session=lambda: None)
        stream, client = orch._build_stream()
        assert stream is not None and client is not None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
class _FakeOrch:
    instances: list = []  # noqa: RUF012

    def __init__(self, config, control_state_path=None, risk_state_path=None):  # noqa: ANN001
        self.config = config
        self.control_state_path = control_state_path
        self.risk_state_path = risk_state_path
        self.broker = MockBroker(equity=1000.0)
        self.universe = SimpleNamespace(tickers=[f"T{i}" for i in range(100)])
        self.run_args = None
        _FakeOrch.instances.append(self)

    def run(self, max_iterations=None, tick_seconds=5.0):  # noqa: ANN001
        self.run_args = (max_iterations, tick_seconds)


@pytest.fixture
def cli(monkeypatch):
    _FakeOrch.instances = []
    monkeypatch.setattr(orch_mod, "Orchestrator", _FakeOrch)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False)
    monkeypatch.setenv("RUKI_ENV", "paper")
    monkeypatch.delenv("RUKI_CONFIRM_LIVE", raising=False)
    monkeypatch.setattr(orch_mod.logging, "basicConfig", lambda **k: None)
    return _FakeOrch


class TestMainCli:
    def test_env_is_required(self, cli):
        with pytest.raises(SystemExit) as exc:
            orch_mod.main([])
        assert exc.value.code == 2

    def test_env_must_be_a_known_value(self, cli):
        with pytest.raises(SystemExit) as exc:
            orch_mod.main(["--env", "moon"])
        assert exc.value.code == 2

    def test_broker_must_be_a_known_value(self, cli):
        with pytest.raises(SystemExit):
            orch_mod.main(["--env", "paper", "--broker", "ibkr"])

    def test_paper_run_passes_iterations_and_tick(self, cli):
        assert orch_mod.main(["--env", "paper", "--iterations", "3", "--tick", "0.5"]) == 0
        (inst,) = cli.instances
        assert inst.run_args == (3, 0.5)
        assert inst.config.environment.value == "paper"

    def test_defaults_run_forever_at_five_seconds(self, cli):
        orch_mod.main(["--env", "paper"])
        assert cli.instances[0].run_args == (None, 5.0)

    def test_broker_flag_overrides_config(self, cli):
        orch_mod.main(["--env", "paper", "--broker", "mock"])
        assert cli.instances[0].config.capital.broker is orch_mod.BrokerName.MOCK

    def test_mock_broker_gets_markets_for_first_sixty_symbols(self, cli):
        orch_mod.main(["--env", "paper", "--broker", "mock"])
        markets = cli.instances[0].broker.markets
        assert len(markets) == 60
        assert "T0" in markets and "T60" not in markets

    def test_verbose_selects_debug_level(self, cli, monkeypatch):
        levels = []
        monkeypatch.setattr(orch_mod.logging, "basicConfig", lambda **k: levels.append(k["level"]))
        orch_mod.main(["--env", "paper", "--verbose"])
        orch_mod.main(["--env", "paper"])
        assert levels == [orch_mod.logging.DEBUG, orch_mod.logging.INFO]

    def test_live_environment_is_gated_by_config_loader(self, cli, monkeypatch):
        """`--env live` tek basina yetmez: yukleyici RUKI_ENV ile capraz dogrular."""
        from src.config.loader import EnvironmentMismatchError

        with pytest.raises(EnvironmentMismatchError):
            orch_mod.main(["--env", "live"])  # RUKI_ENV=paper ile uyusmaz
        assert cli.instances == []
