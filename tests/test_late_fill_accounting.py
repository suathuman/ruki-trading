"""Gec dolan emir ve seviyesiz giris onayi — muhasebe dogru kalmali.

KUSUR 1 (gec dolum): ucustaki emir zaman asiminda brokerde dolmus
bulununca pozisyon sahipleniliyordu ama
  - gunluk sinyal sayaci (`_signals_today`) ARTMIYORDU: gec dolan her
    emir gunluk sinyal sinirini sessizce deliyordu;
  - ayni tick'te aday strateji zincirine devam ediyordu (pozisyon artik
    yerelde varken) ve `paper.open_position` "zaten acik" diye patliyordu;
  - GIRIS bildirimi gitmiyordu: pozisyon sessizce aciliyordu.

KUSUR 2 (seviyesiz onay): broker FILLED dedi ama onayda seviye yoksa
giris fiyati SINYAL fiyati yaziliyordu. Bu hem pozisyonun PnL'ini
yanlis kurar hem de maliyet defterine uydurma bir "0 kayma" gozlemi
ekler (gercek kayma olcumu kirlenir).
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta

import pytest

import src.orchestrator as orch_mod
from src.core.types import Direction
from src.execution.broker_base import BrokerPosition
from src.execution.mock_broker import MockBroker, MockMarket
from src.orchestrator import INFLIGHT_ORDER_TIMEOUT_SECONDS, InflightOrder, Orchestrator
from tests.conftest import make_signal
from tests.test_orchestrator_characterization import NOW, _wire_happy_path
from tests.test_trade_book import _ac, _broker_ve_emir


@pytest.fixture
def orch(config, calendar, tmp_path, monkeypatch):  # noqa: ANN001
    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    o = Orchestrator(config, broker=broker, calendar=calendar)
    o.broker.connect()
    monkeypatch.setattr(orch_mod, "HEARTBEAT_FILE", tmp_path / "hb" / "heartbeat")
    return o


def _broker_pos(entry: float = 101.0) -> BrokerPosition:
    return BrokerPosition(
        broker_deal_id="deal-late", epic="AAPL", ticker="AAPL",
        direction=Direction.LONG, size=2.0,
        entry_price=entry, stop_price=95.0, take_profit=110.0,
    )


def _expired_inflight(o, now):  # noqa: ANN001
    o._inflight_orders["AAPL"] = InflightOrder(
        at=now - timedelta(seconds=INFLIGHT_ORDER_TIMEOUT_SECONDS + 1),
        signal=make_signal(ticker="AAPL"), decision=None, sector="technology",
        estimated_cost=1.0, spread_cost=0.5,
    )


def _broker_filled(o, monkeypatch, entry=101.0):  # noqa: ANN001
    monkeypatch.setattr(o.instruments, "epic_for", lambda t: "AAPL")
    monkeypatch.setattr(o.broker, "get_working_orders", lambda: [])
    monkeypatch.setattr(o.broker, "get_positions", lambda: [_broker_pos(entry)])


# ---------------------------------------------------------------------------
# Kusur 1 — gec dolum
# ---------------------------------------------------------------------------
class TestLateFillCountsAsASignal:
    def test_adopted_late_fill_consumes_the_daily_signal_cap(self, orch, monkeypatch):
        _wire_happy_path(orch, monkeypatch)
        _expired_inflight(orch, NOW)
        _broker_filled(orch, monkeypatch)
        orch._signals_day = orch._signal_day(NOW)
        orch._signals_today = 0

        orch._evaluate_candidates(NOW)

        assert "AAPL" in orch.paper.state.positions
        assert orch._signals_today == 1

    def test_first_event_of_a_new_day_is_not_wiped_by_the_day_roll(self, orch, monkeypatch):
        """Sahiplenme yeni ET gununun ilk olayiysa sayac o gune yazilir;
        ayni gun sonraki bir degerlendirmede sifirlanmamalidir."""
        _wire_happy_path(orch, monkeypatch)
        _expired_inflight(orch, NOW)
        _broker_filled(orch, monkeypatch)
        orch._signals_day = orch._signal_day(NOW - timedelta(days=1))
        orch._signals_today = 3

        orch._evaluate_candidates(NOW)

        assert orch._signals_day == orch._signal_day(NOW)
        assert orch._signals_today == 1

    def test_adopted_ticker_is_not_re_evaluated_in_the_same_tick(self, orch, monkeypatch):
        _, _, opened = _wire_happy_path(orch, monkeypatch)
        _expired_inflight(orch, NOW)
        _broker_filled(orch, monkeypatch)

        orch._evaluate_candidates(NOW)  # patlamamali

        assert opened == []
        assert orch.strategies[0].calls == 0

    def test_late_fill_sends_an_entry_notification(self, orch, monkeypatch):
        _wire_happy_path(orch, monkeypatch)
        _expired_inflight(orch, NOW)
        _broker_filled(orch, monkeypatch, entry=101.0)
        sent: list[str] = []
        monkeypatch.setattr(orch.notifier, "send", lambda msg, *a, **k: sent.append(msg))

        orch._evaluate_candidates(NOW)

        assert any("AAPL" in m and "101" in m for m in sent)

    def test_restart_recovery_does_not_count_as_a_signal(self, orch, monkeypatch):
        """Yeniden baslatmada kurtarilan pozisyon BUGUNUN sinyali degildir."""
        orch._signals_day = orch._signal_day(orch_mod.now_utc())
        orch._signals_today = 0
        orch.paper.adopt_position(signal=make_signal(ticker="AAPL"), broker_position=_broker_pos())
        assert orch._signals_today == 0


# ---------------------------------------------------------------------------
# Kusur 2 — seviyesiz giris onayi
# ---------------------------------------------------------------------------
@pytest.fixture
def eng(config):  # noqa: ANN001
    from src.backtest.paper_engine import PaperEngine

    broker, orders = _broker_ve_emir(config)
    e = PaperEngine(config, broker, orders)
    real = broker.place_order

    def no_level(request):  # noqa: ANN001
        return dataclasses.replace(real(request), filled_price=None)

    broker.place_order = no_level
    return e, broker


def test_levelless_fill_uses_the_resolved_broker_entry_price(eng, config):  # noqa: ANN001
    e, _ = eng
    recorded = []
    e.costs.record = recorded.append
    e.entry_price_resolver = lambda ticker, deal_id: 100.8

    _ac(e, config)

    assert e.state.positions["AAPL"].entry_price == 100.8
    assert len(recorded) == 1 and recorded[0].filled_price == 100.8


def test_unresolvable_levelless_fill_records_no_fake_zero_slippage(eng, config):  # noqa: ANN001
    e, _ = eng
    recorded = []
    e.costs.record = recorded.append
    e.entry_price_resolver = lambda ticker, deal_id: None

    _ac(e, config)

    assert "AAPL" in e.state.positions  # pozisyon yine de kaydedilir
    assert recorded == []


def test_resolver_failure_does_not_break_the_open(eng, config):  # noqa: ANN001
    e, _ = eng
    recorded = []
    e.costs.record = recorded.append

    def boom(ticker, deal_id):  # noqa: ANN001
        raise RuntimeError("broker down")

    e.entry_price_resolver = boom
    _ac(e, config)

    assert "AAPL" in e.state.positions
    assert recorded == []


def test_orchestrator_resolves_entry_from_broker_position_by_deal_id(orch, monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(orch.broker, "get_positions", lambda: [
        BrokerPosition(broker_deal_id="other", epic="AAPL", ticker="AAPL",
                       direction=Direction.LONG, size=1.0, entry_price=1.0,
                       stop_price=None, take_profit=None),
        _broker_pos(entry=100.7),
    ])
    assert orch.paper.entry_price_resolver is not None
    assert orch.paper.entry_price_resolver("AAPL", "deal-late") == 100.7
    assert orch.paper.entry_price_resolver("AAPL", "missing") is None


def test_levelless_fill_through_the_orchestrator_does_not_crash_the_tick(orch, monkeypatch):  # noqa: ANN001
    """Loki: GIRIS bildirimi `filled_price:.2f` ile patliyordu (None)."""
    _wire_happy_path(orch, monkeypatch, stub_open=False)
    real = orch.broker.place_order
    monkeypatch.setattr(
        orch.broker, "place_order",
        lambda req: dataclasses.replace(real(req), filled_price=None),
    )
    sent: list[str] = []
    monkeypatch.setattr(orch.notifier, "send", lambda msg, *a, **k: sent.append(msg))

    orch._evaluate_candidates(NOW)

    pos = orch.paper.state.positions["AAPL"]
    assert any(m.startswith("GIRIS AAPL") and f"{pos.entry_price:.2f}" in m for m in sent)
