"""Kalici red (halted/bilinmeyen enstruman) UCUSTAKI emir sayilmamali.

KUSUR: _submit_with_retry kalici redde submitted=True donuyordu; orkestrator
bunu "brokere ulasti, dolmadi" sanip sembolu zaman asimina kadar kilitliyordu.
"""

from __future__ import annotations

from src.execution.broker_base import OrderStatus
from src.execution.mock_broker import MockBroker, MockMarket
from src.execution.order_manager import OrderManager, OrderManagerConfig
from tests.conftest import make_signal


def _manager(halted: bool) -> OrderManager:
    broker = MockBroker(equity=10000.0)
    broker.set_market(MockMarket("AAPL", price=100.0, is_halted=halted))
    broker.connect()
    return OrderManager(broker, OrderManagerConfig(), sleeper=lambda _s: None)


def test_halted_red_ucustaki_emir_degildir():
    outcome = _manager(halted=True).submit(make_signal(ticker="AAPL"), 1.0, "AAPL")
    assert outcome.result is not None
    assert outcome.result.status is OrderStatus.REJECTED
    assert outcome.submitted is False
    assert "halted" in outcome.reason
    assert outcome.attempts == 1  # kalici red tekrar denenmez


def test_bilinmeyen_enstruman_ucustaki_emir_degildir():
    outcome = _manager(halted=False).submit(make_signal(ticker="ZZZ"), 1.0, "ZZZ", verify_quote=False)
    assert outcome.submitted is False
    assert outcome.attempts == 1
