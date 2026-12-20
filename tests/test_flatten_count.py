"""/flatten yalnizca GERCEKTEN kapanan pozisyonlari 'kapatildi' diye sayar."""

from __future__ import annotations

from src.execution.broker_base import OrderResult, OrderStatus
from src.execution.mock_broker import MockBroker, MockMarket
from src.orchestrator import Orchestrator


def test_flatten_yalniz_filled_sayar(config, calendar):  # noqa: ANN001
    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    o = Orchestrator(config, broker=broker, calendar=calendar)
    o.broker.connect()
    o.orders.flatten_all = lambda: [
        OrderResult("a", OrderStatus.FILLED),
        OrderResult("b", OrderStatus.REJECTED, reject_reason="MARKET_CLOSED"),
        OrderResult("c", OrderStatus.PENDING),
    ]
    msg = o._flatten()
    assert msg.startswith("1 pozisyon")
    assert "2" in msg and "kapatilamadi" in msg
