"""Bilinmeyen sonuclu POST ikinci emre yol acmamali (cift pozisyon).

KUSUR: requests.Timeout/ConnectionError BrokerError degildir; emir yoneticisi
yakalamaz, istisna tick'e kadar kacar, ucustaki kilit kurulmaz ve brokere
ULASMIS emir icin sonraki tick YENI emir gonderirdi. BrokerError sonrasi
yeniden deneme de brokerda pozisyon var mi bakmadan ayni emri tekrar yollardi.
"""

from __future__ import annotations

import pytest

from src.execution.broker_base import (
    BrokerError,
    BrokerPosition,
    OrderNotSent,
    OrderResult,
    OrderStatus,
)
from src.execution.mock_broker import MockBroker, MockMarket
from src.execution.order_manager import OrderManager, OrderManagerConfig
from tests.conftest import make_signal
from tests.test_capital_broker_http import FakeHTTP, FakeResp, _broker, _req


def _mgr(place, positions=lambda: []):  # noqa: ANN001
    broker = MockBroker(equity=10000.0)
    broker.set_market(MockMarket("AAPL", price=100.0))
    broker.connect()
    calls = []

    def wrapped(request):  # noqa: ANN001
        calls.append(request)
        return place(len(calls), request)

    broker.place_order = wrapped
    broker.get_positions = positions
    return OrderManager(broker, OrderManagerConfig(), sleeper=lambda _s: None), calls


def _pos():
    from src.core.types import Direction

    return BrokerPosition(
        broker_deal_id="D", epic="AAPL", ticker="AAPL", direction=Direction.LONG,
        size=1.0, entry_price=100.0, stop_price=95.0, take_profit=110.0,
    )


def test_non_broker_error_is_unknown_outcome_not_escaping():
    def place(n, req):  # noqa: ANN001
        raise ConnectionError("timeout after POST")

    m, calls = _mgr(place)
    out = m.submit(make_signal(ticker="AAPL"), 1.0, "AAPL")
    assert out.submitted is True
    assert out.result.status is OrderStatus.PENDING
    assert len(calls) == 1


def test_broker_error_with_position_present_does_not_resend():
    def place(n, req):  # noqa: ANN001
        raise BrokerError("504 after send")

    m, calls = _mgr(place, positions=lambda: [_pos()])
    out = m.submit(make_signal(ticker="AAPL"), 1.0, "AAPL")
    assert out.submitted is True and out.result.status is OrderStatus.PENDING
    assert len(calls) == 1


def test_broker_error_with_unreadable_positions_does_not_resend():
    def place(n, req):  # noqa: ANN001
        raise BrokerError("504")

    def boom():
        raise BrokerError("positions down")

    m, calls = _mgr(place, positions=boom)
    out = m.submit(make_signal(ticker="AAPL"), 1.0, "AAPL")
    assert out.submitted is True and len(calls) == 1


def test_broker_error_with_no_position_retries():
    def place(n, req):  # noqa: ANN001
        if n == 1:
            raise BrokerError("504")
        return OrderResult(req.deal_reference, OrderStatus.FILLED, "D", 1.0, 100.0)

    m, calls = _mgr(place)
    out = m.submit(make_signal(ticker="AAPL"), 1.0, "AAPL")
    assert len(calls) == 2 and out.is_filled


def test_order_not_sent_retries_without_position_check():
    def place(n, req):  # noqa: ANN001
        if n == 1:
            raise OrderNotSent("session down")
        return OrderResult(req.deal_reference, OrderStatus.FILLED, "D", 1.0, 100.0)

    def boom():
        raise AssertionError("positions must not be consulted")

    m, calls = _mgr(place, positions=boom)
    assert m.submit(make_signal(ticker="AAPL"), 1.0, "AAPL").is_filled
    assert len(calls) == 2


def test_capital_post_timeout_returns_pending():
    b, http = _broker()
    http.add("POST", "/api/v1/positions", TimeoutError("read timeout"))
    res = b.place_order(_req())
    assert res.status is OrderStatus.PENDING


def test_capital_confirm_timeout_returns_pending():
    b, http = _broker()
    http.add("POST", "/api/v1/positions", FakeResp(200, {"dealReference": "o_1"}))
    http.add("GET", "/api/v1/confirms/o_1", TimeoutError("read timeout"))
    assert b.place_order(_req()).status is OrderStatus.PENDING


def test_capital_session_failure_is_order_not_sent():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", FakeResp(500, text="down"))
    b, _ = _broker(http)
    with pytest.raises(OrderNotSent):
        b.place_order(_req())




def test_last_attempt_broker_error_with_position_is_unknown_not_cancelled():
    """D1: son denemede BrokerError + brokerda pozisyon => iptal degil, ucustaki (PENDING)."""
    def place(n, req):  # noqa: ANN001
        if n < 3:
            raise OrderNotSent("down")
        raise BrokerError("504 after send")

    m, calls = _mgr(place, positions=lambda: [_pos()])
    out = m.submit(make_signal(ticker="AAPL"), 1.0, "AAPL")
    assert len(calls) == 3
    assert out.submitted is True and out.result.status is OrderStatus.PENDING


def test_last_attempt_broker_error_without_position_is_cancelled():
    def place(n, req):  # noqa: ANN001
        raise BrokerError("504")

    m, calls = _mgr(place)
    out = m.submit(make_signal(ticker="AAPL"), 1.0, "AAPL")
    assert len(calls) == 3 and out.submitted is False


@pytest.mark.parametrize("code", [500, 502, 503, 504, 408])
def test_capital_post_5xx_and_408_are_pending(code):
    """D2: sunucu hatasi/zaman asimi emri islemis olabilir => PENDING."""
    b, http = _broker()
    http.add("POST", "/api/v1/positions", FakeResp(code, text="unknown error"))
    assert b.place_order(_req()).status is OrderStatus.PENDING


def test_capital_post_429_and_400_stay_rejected():
    for code in (429, 400):
        b, http = _broker()
        http.add("POST", "/api/v1/positions", FakeResp(code, text="x"))
        assert b.place_order(_req()).status is OrderStatus.REJECTED


def test_5xx_with_unknown_in_body_is_in_flight_not_permanent_rejection():
    from src.execution.capital_com import CapitalComBroker  # noqa: F401

    b, http = _broker()
    http.add("POST", "/api/v1/positions", FakeResp(503, text="unknown error"))
    http.add("GET", "/api/v1/positions", FakeResp(200, {"positions": []}))
    m = OrderManager(b, OrderManagerConfig(), sleeper=lambda _s: None)
    out = m.submit(make_signal(ticker="AAPL"), 1.0, "AAPL.US", verify_quote=False)
    assert out.submitted is True and out.result.status is OrderStatus.PENDING


def test_rejected_5xx_result_is_never_permanent():
    class _B:
        def place_order(self, request):  # noqa: ANN001
            return OrderResult(request.deal_reference, OrderStatus.REJECTED,
                               reject_reason="HTTP 503: unknown", raw={"status_code": 503})

        def get_positions(self):
            return []

    m = OrderManager(_B(), OrderManagerConfig(), sleeper=lambda _s: None)  # type: ignore[arg-type]
    out = m.submit(make_signal(ticker="AAPL"), 1.0, "AAPL", verify_quote=False)
    assert out.attempts == 3  # kalici sayilmadi, tekrar denendi (sonra iptal)
