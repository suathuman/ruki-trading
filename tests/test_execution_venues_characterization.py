"""Characterization: order manager, Alpaca broker (HTTP faked), mock broker, venues."""

from __future__ import annotations

import inspect
import logging

import pytest
import requests

from src.config.schema import Environment
from src.core.types import Direction
from src.cost.venues import (
    ALPACA_SHARES,
    CAPITAL_CFD,
    PROFILES,
    Venue,
    VenueComparison,
    compare_venues,
    render_comparison,
)
from src.execution.alpaca_broker import AlpacaBroker, AlpacaCredentials
from src.execution.broker_base import (
    BrokerError,
    BrokerPosition,
    OrderNotSent,
    OrderRequest,
    OrderResult,
    OrderStatus,
    OrderType,
)
from src.execution.mock_broker import MockBroker, MockBrokerConfig, MockMarket
from src.execution.order_manager import (
    ExecutionOutcome,
    OrderManager,
    OrderManagerConfig,
    make_deal_reference,
)
from tests.conftest import make_signal
from tests.test_alpaca_broker import FakeResponse, FakeSession

# ------------------------------------------------------------ order manager


def _mock(price=100.0, **cfg) -> MockBroker:
    b = MockBroker(
        equity=10000.0,
        config=MockBrokerConfig(
            reject_probability=cfg.pop("reject_probability", 0.0),
            partial_fill_probability=cfg.pop("partial_fill_probability", 0.0),
            **cfg,
        ),
    )
    b.set_market(MockMarket("AAPL", price=price))
    b.connect()
    return b


def _mgr(broker, **cfg) -> tuple[OrderManager, list[float]]:
    sleeps: list[float] = []
    return OrderManager(broker, OrderManagerConfig(**cfg), sleeper=sleeps.append), sleeps


class TestDealReference:
    def test_deterministic_and_input_sensitive(self):
        s = make_signal()
        assert make_deal_reference(s, 1.0) == make_deal_reference(s, 1.0)
        assert make_deal_reference(s, 1.0) != make_deal_reference(s, 2.0)
        assert make_deal_reference(s, 1.0) != make_deal_reference(s, 1.0, "retry")
        assert make_deal_reference(s, 1.0) != make_deal_reference(make_signal(strategy="x"), 1.0)
        ref = make_deal_reference(s, 1.0)
        assert ref.startswith("RUKI") and ref == ref.upper() and len(ref) == 24


class TestOutcomeStr:
    def test_variants(self):
        assert str(ExecutionOutcome(False, None, None, 0, "x")) == "gonderilmedi: x"
        assert str(ExecutionOutcome(True, None, None, 1, "y")) == "sonuc yok: y"
        r = OrderResult("r", OrderStatus.FILLED, filled_size=2.0, filled_price=10.0)
        o = ExecutionOutcome(True, r, None, 1)
        assert str(o) == "filled: 2.0 @ 10.0" and o.is_filled
        assert not ExecutionOutcome(True, OrderResult("r", OrderStatus.PENDING), None, 1).is_filled


class TestSubmit:
    def test_zero_size_not_sent(self):
        b = _mock()
        m, _ = _mgr(b)
        out = m.submit(make_signal(), 0.0, "AAPL")
        assert not out.submitted and b.order_log == []

    def test_quote_failure_blocks_order(self):
        m, _ = _mgr(_mock())
        out = m.submit(make_signal(), 1.0, "NOPE")
        assert not out.submitted and "kotasyon" in out.reason

    def test_quote_deviation_blocks_and_carries_quote(self):
        b = _mock(price=110.0)
        m, _ = _mgr(b)
        out = m.submit(make_signal(entry=100.0), 1.0, "AAPL")
        assert not out.submitted and out.quote_at_submit is not None
        assert "sapiyor" in out.reason and b.order_log == []

    def test_deviation_uses_bid_for_short(self):
        b = _mock(price=100.0)
        m, _ = _mgr(b)
        out = m.submit(make_signal(direction=Direction.SHORT, entry=100.0), 1.0, "AAPL")
        assert out.submitted and out.request.limit_price < 100.0

    def test_verify_quote_off_skips_broker_quote_and_uses_signal_price(self):
        b = _mock(price=150.0)
        m, _ = _mgr(b)
        out = m.submit(make_signal(entry=100.0), 1.0, "AAPL", verify_quote=False)
        assert out.submitted and out.quote_at_submit is None
        assert out.request.limit_price == pytest.approx(100.1)

    def test_market_order_has_no_limit(self):
        m, _ = _mgr(_mock(), order_type=OrderType.MARKET)
        out = m.submit(make_signal(), 1.0, "AAPL")
        assert out.request.limit_price is None and out.request.order_type is OrderType.MARKET

    def test_invalid_bracket_never_reaches_broker(self):
        b = _mock()
        m, _ = _mgr(b)

        sig = make_signal()
        object.__setattr__(sig, "stop_price", -1.0)  # bypass validation: frozen dataclass
        out = m.submit(sig, 1.0, "AAPL", verify_quote=False)
        assert not out.submitted and "gecersiz emir" in out.reason and b.order_log == []

    def test_metadata_carries_strategy(self):
        m, _ = _mgr(_mock())
        out = m.submit(make_signal(strategy="s1"), 1.0, "AAPL")
        assert out.request.metadata["strategy"] == "s1"


class TestIdempotencyAndInflight:
    def test_second_identical_submit_not_resent(self):
        b = _mock()
        m, _ = _mgr(b)
        s = make_signal()
        first = m.submit(s, 1.0, "AAPL")
        second = m.submit(s, 1.0, "AAPL")
        assert len(b.order_log) == 1
        assert second.submitted and second.attempts == 0 and second.result is first.result
        assert "idempotency" in second.reason

    def test_different_size_is_a_new_order(self):
        b = _mock()
        m, _ = _mgr(b)
        s = make_signal()
        m.submit(s, 1.0, "AAPL")
        m.submit(s, 2.0, "AAPL")
        assert len(b.order_log) == 2

    def test_rejected_result_is_not_remembered(self):
        b = _mock(reject_probability=1.0)
        m, _ = _mgr(b, max_retries=1)
        s = make_signal()
        m.submit(s, 1.0, "AAPL")
        b.cfg.reject_probability = 0.0
        out = m.submit(s, 1.0, "AAPL")
        assert out.is_filled and len(b.order_log) == 2

    def test_unknown_outcome_is_not_remembered_in_submitted_map(self):
        """Unknown outcome: caller (orchestrator) owns the inflight lock; the manager
        itself keeps no idempotency entry, so only the orchestrator lock protects."""
        b = _mock()
        b.place_order = lambda r: (_ for _ in ()).throw(ConnectionError("timeout"))
        m, _ = _mgr(b)
        out = m.submit(make_signal(), 1.0, "AAPL")
        assert out.submitted and out.result.status is OrderStatus.PENDING
        assert m._submitted == {}


class TestRetry:
    def test_order_not_sent_retries_with_exponential_backoff_then_cancels(self):
        b = _mock()
        b.simulate_disconnect()
        # get_quote guards too; bypass quote verification to reach place_order
        m, sleeps = _mgr(b)
        out = m.submit(make_signal(), 1.0, "AAPL", verify_quote=False)
        assert not out.submitted and out.attempts == 3 and "3 deneme sonrasi iptal" in out.reason
        assert sleeps == [0.5, 1.0]  # no sleep after the last attempt

    def test_order_not_sent_then_success(self):
        b = _mock()
        calls = {"n": 0}
        real = b.place_order

        def flaky(r):
            calls["n"] += 1
            if calls["n"] < 3:
                raise OrderNotSent("down")
            return real(r)

        b.place_order = flaky
        m, sleeps = _mgr(b)
        out = m.submit(make_signal(), 1.0, "AAPL")
        assert out.is_filled and out.attempts == 3 and sleeps == [0.5, 1.0]

    def test_broker_error_without_position_retries_and_checks_positions_each_time(self):
        b = _mock()
        checks = {"n": 0}

        def pos():
            checks["n"] += 1
            return []

        b.get_positions = pos
        b.place_order = lambda r: (_ for _ in ()).throw(BrokerError("500"))
        m, sleeps = _mgr(b)
        out = m.submit(make_signal(), 1.0, "AAPL")
        assert not out.submitted and checks["n"] == 3 and sleeps == [0.5, 1.0]

    def test_broker_error_last_attempt_with_position_is_unknown_not_cancel(self):
        b = _mock()
        n = {"n": 0}

        def pos():
            n["n"] += 1
            return [_pos()] if n["n"] == 3 else []

        b.get_positions = pos
        b.place_order = lambda r: (_ for _ in ()).throw(BrokerError("500"))
        m, _ = _mgr(b)
        out = m.submit(make_signal(), 1.0, "AAPL")
        assert out.submitted and out.attempts == 3 and out.result.status is OrderStatus.PENDING

    def test_unreadable_positions_means_unknown_never_resend(self, caplog):
        b = _mock()
        placed = {"n": 0}

        def place(r):
            placed["n"] += 1
            raise BrokerError("500")

        b.place_order = place
        b.get_positions = lambda: (_ for _ in ()).throw(RuntimeError("db"))
        m, _ = _mgr(b)
        with caplog.at_level(logging.ERROR):
            out = m.submit(make_signal(), 1.0, "AAPL")
        assert out.submitted and placed["n"] == 1

    def test_rejection_retried_then_cancelled(self):
        b = _mock(reject_probability=1.0)
        m, sleeps = _mgr(b)
        out = m.submit(make_signal(), 1.0, "AAPL")
        assert not out.submitted and out.attempts == 3 and len(b.order_log) == 3
        assert sleeps == [0.5, 1.0]

    def test_permanent_rejection_stops_immediately(self):
        b = _mock()
        b.markets["AAPL"].is_halted = True
        m, sleeps = _mgr(b)
        out = m.submit(make_signal(), 1.0, "AAPL")
        assert not out.submitted and out.attempts == 1 and out.result is not None
        assert sleeps == []

    def test_http_5xx_rejection_with_permanent_word_is_still_retried(self):
        b = _mock()
        n = {"n": 0}

        def place(r):
            n["n"] += 1
            return OrderResult(
                r.deal_reference,
                OrderStatus.REJECTED,
                reject_reason="unknown upstream",
                raw={"status_code": 503},
            )

        b.place_order = place
        m, _ = _mgr(b)
        out = m.submit(make_signal(), 1.0, "AAPL")
        assert n["n"] == 3 and not out.submitted

    @pytest.mark.parametrize(
        "reason,expected",
        [
            ("Instrument HALTED", True),
            ("not tradeable now", True),
            ("market closed", True),
            ("insufficient buying power", True),
            ("gecici likidite", False),
            ("", False),
            (None, False),
        ],
    )
    def test_permanent_rejection_classifier(self, reason, expected):
        assert OrderManager._is_permanent_rejection(reason) is expected


class TestPartialFill:
    def test_partial_fill_with_stop_is_quiet(self, caplog):
        b = _mock(partial_fill_probability=1.0)
        m, _ = _mgr(b)
        with caplog.at_level(logging.CRITICAL):
            out = m.submit(make_signal(), 10.0, "AAPL")
        assert out.result.is_partial and out.result.filled_size < 10.0
        assert not caplog.records

    def test_partial_fill_unprotected_position_is_critical(self, caplog):
        b = _mock(partial_fill_probability=1.0)
        real = b.get_positions

        def stripped():
            import dataclasses

            return [dataclasses.replace(p, stop_price=None) for p in real()]

        b.get_positions = stripped
        m, _ = _mgr(b)
        with caplog.at_level(logging.CRITICAL):
            m.submit(make_signal(), 10.0, "AAPL")
        assert any("KORUMASIZ" in r.message for r in caplog.records)

    def test_verify_protection_survives_unreadable_positions(self, caplog):
        b = _mock(partial_fill_probability=1.0)
        b.get_positions = lambda: (_ for _ in ()).throw(BrokerError("x"))
        m, _ = _mgr(b)
        with caplog.at_level(logging.ERROR):
            out = m.submit(make_signal(), 10.0, "AAPL")
        assert out.submitted and any("koruma dogrulanamadi" in r.message for r in caplog.records)


def test_close_and_flatten_delegate():
    b = _mock()
    m, _ = _mgr(b)
    out = m.submit(make_signal(), 1.0, "AAPL")
    res = m.close(out.result.broker_deal_id)
    assert res.status is OrderStatus.FILLED and b.get_positions() == []
    m.submit(make_signal(ticker="AAPL", strategy="z"), 1.0, "AAPL")
    m.flatten_all()
    assert b.get_positions() == []


def _pos(epic="AAPL"):
    return BrokerPosition("D", epic, epic, Direction.LONG, 1.0, 100.0, 95.0, 110.0)


# ------------------------------------------------------------- mock broker


class TestMockBroker:
    def test_unknown_instrument_rejected_and_logged(self):
        b = _mock()
        req = _req(epic="ZZZ")
        res = b.place_order(req)
        assert res.status is OrderStatus.REJECTED and b.order_log[-1][1] is res

    def test_halted_instrument_rejected_and_not_tradable(self):
        b = _mock()
        b.markets["AAPL"].is_halted = True
        assert b.place_order(_req()).reject_reason == "enstruman halted"
        assert b.find_instrument("AAPL").is_tradable is False
        assert b.find_instrument("NOPE") is None

    def test_fill_slippage_is_adverse_for_both_sides(self):
        b = _mock()
        long_fill = b.place_order(_req()).filled_price
        short_fill = b.place_order(
            _req(direction=Direction.SHORT, stop_price=105.0, take_profit=90.0)
        ).filled_price
        q = b.markets["AAPL"].quote()
        assert long_fill > q.ask and short_fill < q.bid

    def test_partial_fill_ratio_bounds(self):
        b = _mock(partial_fill_probability=1.0, partial_fill_min_ratio=0.5)
        res = b.place_order(_req(size=10.0))
        assert res.status is OrderStatus.PARTIALLY_FILLED and 5.0 <= res.filled_size < 10.0
        assert b.get_positions()[0].size == res.filled_size

    def test_seeded_runs_are_reproducible(self):
        def run():
            b = _mock(reject_probability=0.5, seed=7)
            return [b.place_order(_req()).status for _ in range(10)]

        assert run() == run()

    def test_close_unknown_position_rejected(self):
        assert _mock().close_position("nope").reject_reason == "pozisyon yok"

    def test_partial_close_keeps_remainder_and_realizes_pnl(self):
        b = _mock()
        res = b.place_order(_req(size=10.0))
        b.set_price("AAPL", 110.0)
        out = b.close_position(res.broker_deal_id, 4.0)
        assert out.filled_size == 4.0 and out.raw["realized_pnl"] > 0
        assert b.get_positions()[0].size == pytest.approx(6.0)
        assert b.realized_pnl == pytest.approx(out.raw["realized_pnl"])
        b.close_position(res.broker_deal_id)
        assert b.get_positions() == []

    def test_close_short_pnl_sign(self):
        b = _mock()
        res = b.place_order(_req(direction=Direction.SHORT, stop_price=105.0, take_profit=90.0))
        b.set_price("AAPL", 90.0)
        assert b.close_position(res.broker_deal_id).raw["realized_pnl"] > 0

    def test_close_when_market_removed_uses_entry_price(self):
        b = _mock()
        res = b.place_order(_req())
        pos_entry = b.get_positions()[0].entry_price
        del b.markets["AAPL"]
        out = b.close_position(res.broker_deal_id)
        assert out.filled_price == pos_entry and out.raw["realized_pnl"] == 0.0

    def test_update_stop(self):
        b = _mock()
        res = b.place_order(_req())
        assert b.update_stop(res.broker_deal_id, 97.0) is True
        assert b.get_positions()[0].stop_price == 97.0 and b.stop_updates == 1
        assert b.update_stop("nope", 1.0) is False and b.stop_updates == 1

    def test_trigger_stops_long_and_short_and_skips_missing(self):
        b = _mock()
        b.place_order(_req(stop_price=95.0))
        b.place_order(_req(direction=Direction.SHORT, stop_price=105.0, take_profit=90.0))
        assert b.trigger_stops() == []
        b.set_price("AAPL", 94.0)
        assert len(b.trigger_stops()) == 1  # the long
        b.set_price("AAPL", 106.0)
        assert len(b.trigger_stops()) == 1  # the short
        assert b.get_positions() == []

    def test_trigger_stops_ignores_position_without_market_or_stop(self):
        b = _mock()
        b.inject_ghost_position(_pos("GHOST"))
        b.inject_ghost_position(
            BrokerPosition("N", "AAPL", "AAPL", Direction.LONG, 1.0, 100.0, None, None)
        )
        b.set_price("AAPL", 1.0)
        assert b.trigger_stops() == []

    def test_account_reflects_unrealized_and_margin(self):
        b = _mock()
        b.place_order(_req(size=10.0))
        b.set_price("AAPL", 110.0)
        acc = b.get_account()
        assert acc.balance == 10000.0 and acc.equity > 10000.0 and acc.used_margin > 0
        assert acc.available_margin == pytest.approx(acc.equity - acc.used_margin)

    def test_account_ignores_positions_without_market(self):
        b = _mock()
        b.inject_ghost_position(_pos("GHOST"))
        acc = b.get_account()
        assert acc.equity == 10000.0 and acc.used_margin == pytest.approx(100.0 * 0.20)

    def test_disconnect_guards_every_read_and_write(self):
        b = _mock()
        b.simulate_disconnect()
        with pytest.raises(OrderNotSent):
            b.get_quote("AAPL")
        for fn in (b.get_positions, b.get_working_orders, b.get_account):
            with pytest.raises(OrderNotSent):
                fn()
        with pytest.raises(OrderNotSent):
            b.place_order(_req())
        with pytest.raises(OrderNotSent):
            b.close_position("x")
        b.connect()
        assert b.get_positions() == []

    def test_cancel_order_unknown_false(self):
        assert _mock().cancel_order("x") is False

    def test_set_price_unknown_ticker_noop(self):
        b = _mock()
        b.set_price("ZZZ", 1.0)
        assert "ZZZ" not in b.markets

    def test_quote_spread(self):
        q = MockMarket("X", 100.0, spread_pct=0.01).quote()
        assert q.ask - q.bid == pytest.approx(1.0)


def _req(**kw) -> OrderRequest:
    base = dict(
        deal_reference="R1",
        epic="AAPL",
        ticker="AAPL",
        direction=Direction.LONG,
        size=1.0,
        order_type=OrderType.MARKET,
        stop_price=95.0,
        take_profit=110.0,
    )
    base.update(kw)
    return OrderRequest(**base)


# ----------------------------------------------------------- alpaca broker


class StrictSession(FakeSession):
    """Rejects kwargs that the real requests.Session.request does not accept."""

    def request(self, method, url, **kwargs):  # noqa: ANN001, ANN201
        inspect.signature(requests.Session.request).bind(None, method, url, **kwargs)
        return super().request(method, url, **kwargs)


def _ab(responses=None) -> tuple[AlpacaBroker, StrictSession]:
    s = StrictSession(responses or {})
    return AlpacaBroker(Environment.DEMO, credentials=AlpacaCredentials("k", "s"), session=s), s


class TestAlpacaHttp:
    def test_connect_non_200(self):
        b, _ = _ab({("GET", "/v2/account"): FakeResponse(401, text="nope")})
        with pytest.raises(BrokerError, match="401"):
            b.connect()

    def test_disconnect_flag(self):
        b, _ = _ab({("GET", "/v2/account"): FakeResponse(200, {"status": "ACTIVE"})})
        b.connect()
        b.disconnect()
        assert b._connected is False

    def test_headers_and_timeout_sent(self):
        b, s = _ab({("GET", "/v2/clock"): FakeResponse(200, {"is_open": True})})
        assert b.is_market_open() is True
        _m, _p, kw = s.calls[0]
        assert kw["headers"]["APCA-API-KEY-ID"] == "k" and kw["timeout"] == 20

    def test_is_market_open_false_on_error_or_closed(self):
        b, _ = _ab({("GET", "/v2/clock"): FakeResponse(500)})
        assert b.is_market_open() is False
        b2, _ = _ab({("GET", "/v2/clock"): FakeResponse(200, {"is_open": False})})
        assert b2.is_market_open() is False

    def test_quote_http_error_and_data_host_and_timestamp(self):
        b, s = _ab({("GET", "/quotes/latest"): FakeResponse(503)})
        with pytest.raises(BrokerError, match="503"):
            b.get_quote("AAPL")
        b2, s2 = _ab(
            {
                ("GET", "/quotes/latest"): FakeResponse(
                    200, {"quote": {"bp": 99.0, "ap": 101.0, "t": "2026-03-03T16:00:00Z"}}
                )
            }
        )
        q = b2.get_quote("AAPL")
        assert (q.bid, q.ask) == (99.0, 101.0) and q.ts.hour == 16
        assert s2.calls[0][2]["params"] == {"feed": "iex"}

    def test_quote_bad_timestamp_falls_back_to_now(self):
        b, _ = _ab(
            {
                ("GET", "/quotes/latest"): FakeResponse(
                    200, {"quote": {"bp": 99.0, "ap": 101.0, "t": "garbage"}}
                )
            }
        )
        assert b.get_quote("AAPL").ask == 101.0

    def test_quote_zero_bid_refused(self):
        b, _ = _ab({("GET", "/quotes/latest"): FakeResponse(200, {"quote": {"bp": 0, "ap": 5}})})
        with pytest.raises(BrokerError, match="bid/ask yok"):
            b.get_quote("AAPL")

    def test_instrument_cached_not_found_and_not_tradable(self):
        b, s = _ab(
            {
                ("GET", "/v2/assets/"): FakeResponse(
                    200,
                    {"tradable": True, "symbol": "AAPL", "name": "Apple", "fractionable": False},
                )
            }
        )
        i1 = b.find_instrument("AAPL")
        assert i1.deal_size_step == 1.0
        assert b.find_instrument("AAPL") is i1 and len(s.calls) == 1
        nf, _ = _ab({("GET", "/v2/assets/"): FakeResponse(404)})
        assert nf.find_instrument("X") is None
        nt, _ = _ab({("GET", "/v2/assets/"): FakeResponse(200, {"tradable": False})})
        assert nt.find_instrument("X") is None

    def test_place_order_market_body_sell_and_rounding(self):
        b, s = _ab(
            {("POST", "/v2/orders"): FakeResponse(200, {"id": "O1", "status": "new", "qty": "2"})}
        )
        res = b.place_order(
            _req(direction=Direction.SHORT, size=2.0, stop_price=105.126, take_profit=90.004)
        )
        body = s.calls[0][2]["json"]
        assert body["side"] == "sell" and body["type"] == "market" and "limit_price" not in body
        assert body["stop_loss"] == {"stop_price": "105.13"} and body["take_profit"] == {
            "limit_price": "90.0"
        }
        assert body["order_class"] == "bracket" and body["client_order_id"] == "R1"
        assert res.status is OrderStatus.PENDING and res.broker_deal_id == "O1"

    def test_place_order_limit_falls_back_to_stop_when_no_limit_price(self):
        b, s = _ab({("POST", "/v2/orders"): FakeResponse(200, {"status": "new"})})
        b.place_order(_req(order_type=OrderType.LIMIT, limit_price=100.0))
        assert s.calls[0][2]["json"]["limit_price"] == "100.0"

    def test_place_order_http_error_carries_status_code_for_retry_logic(self):
        b, _ = _ab({("POST", "/v2/orders"): FakeResponse(503, text="busy")})
        res = b.place_order(_req())
        assert res.status is OrderStatus.REJECTED and res.raw == {"status_code": 503}
        assert res.reject_reason.startswith("HTTP 503")

    def test_place_order_422_is_rejected_without_status_code(self):
        b, _ = _ab({("POST", "/v2/orders"): FakeResponse(422, text="bad stop")})
        res = b.place_order(_req())
        assert "bracket reddedildi" in res.reject_reason and res.raw == {}

    @pytest.mark.parametrize(
        "payload,status",
        [
            (
                {"status": "filled", "filled_qty": "1", "qty": "1", "filled_avg_price": "10"},
                OrderStatus.FILLED,
            ),
            (
                {"status": "partially_filled", "filled_qty": "1", "qty": "2"},
                OrderStatus.PARTIALLY_FILLED,
            ),
            ({"status": "accepted", "filled_qty": "1", "qty": "2"}, OrderStatus.PARTIALLY_FILLED),
            ({"status": "accepted", "filled_qty": "0", "qty": "2"}, OrderStatus.PENDING),
            ({"status": "canceled", "reason": "x"}, OrderStatus.REJECTED),
            ({"status": "expired"}, OrderStatus.REJECTED),
            ({}, OrderStatus.PENDING),
        ],
    )
    def test_result_status_mapping(self, payload, status):
        b, _ = _ab()
        assert b._result_from_order("R", payload).status is status

    def test_close_position_params_and_failure(self):
        b, s = _ab(
            {
                ("DELETE", "/v2/positions/AAPL"): FakeResponse(
                    200, {"id": "C", "status": "filled", "filled_qty": "1", "qty": "1"}
                )
            }
        )
        b.close_position("AAPL")
        assert s.calls[0][2]["params"] == {"percentage": "100"}
        res = b.close_position("AAPL", 2.5)
        assert s.calls[1][2]["params"] == {"qty": "2.5"} and res.deal_reference == "close-AAPL"
        bad, _ = _ab({("DELETE", "/v2/positions/"): FakeResponse(404, text="none")})
        r = bad.close_position("AAPL")
        assert r.status is OrderStatus.REJECTED and "404" in r.reject_reason

    def test_positions_error_and_protection_fallback(self):
        b, _ = _ab({("GET", "/v2/positions"): FakeResponse(500)})
        with pytest.raises(BrokerError):
            b.get_positions()
        pos = FakeResponse(
            200,
            [
                {
                    "symbol": "AAPL",
                    "qty": "3",
                    "avg_entry_price": "10",
                    "current_price": "11",
                    "unrealized_pl": "3",
                }
            ],
        )
        # open-orders lookup failing must NOT hide the position (stop shown as missing)
        b2, _ = _ab({("GET", "/v2/positions"): pos, ("GET", "/v2/orders"): FakeResponse(500)})
        p = b2.get_positions()[0]
        assert p.size == 3.0 and p.stop_price is None and not p.has_stop
        assert p.current_price == 11.0 and p.unrealized_pnl == 3.0

    def test_protection_levels_exception_swallowed(self):
        b, _ = _ab()
        b._request = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("net"))
        assert b._protection_levels() == {}

    def test_protection_levels_parse(self):
        orders = [
            {"symbol": "A", "type": "stop", "stop_price": "9"},
            {"symbol": "A", "type": "limit", "limit_price": "12"},
            {"symbol": "B", "type": "stop_limit", "stop_price": "5"},
            {"type": "stop", "stop_price": "1"},
        ]
        b, _ = _ab({("GET", "/v2/orders"): FakeResponse(200, orders)})
        assert b._protection_levels() == {"A": (9.0, 12.0), "B": (5.0, None)}

    def test_working_orders_and_cancel(self):
        orders = [
            {"id": 1, "symbol": "A", "side": "buy", "qty": "2", "limit_price": "10"},
            {"id": 2, "symbol": "B", "side": "sell", "qty": "1"},
        ]
        b, _ = _ab(
            {
                ("GET", "/v2/orders"): FakeResponse(200, orders),
                ("DELETE", "/v2/orders/1"): FakeResponse(204),
                ("DELETE", "/v2/orders/2"): FakeResponse(404),
            }
        )
        o = b.get_working_orders()
        assert o[0].order_type is OrderType.LIMIT and o[0].direction is Direction.LONG
        assert o[1].order_type is OrderType.MARKET and o[1].direction is Direction.SHORT
        assert b.cancel_order("1") is True and b.cancel_order("2") is False
        bad, _ = _ab({("GET", "/v2/orders"): FakeResponse(500)})
        with pytest.raises(BrokerError):
            bad.get_working_orders()

    def test_account_error_and_used_margin_floor(self):
        bad, _ = _ab({("GET", "/v2/account"): FakeResponse(500)})
        with pytest.raises(BrokerError):
            bad.get_account()
        b, _ = _ab(
            {
                ("GET", "/v2/account"): FakeResponse(
                    200, {"equity": "100", "cash": "150", "buying_power": "300"}
                )
            }
        )
        acc = b.get_account()
        assert acc.used_margin == 0.0 and acc.currency == "USD" and acc.available_margin == 300.0

    @pytest.mark.xfail(
        strict=True,
        reason="BUG: src/execution/alpaca_broker.py:240 passes `json_body=` to _request -> "
        "requests.Session.request raises TypeError; trailing-stop update on Alpaca can never work",
    )
    def test_update_stop_sends_valid_request(self):
        b, s = _ab({("PATCH", "/v2/orders/X"): FakeResponse(200)})
        assert b.update_stop("X", 97.456) is True
        assert s.calls[0][2]["json"] == {"stop_price": "97.46"}


# ------------------------------------------------------------------- venues


class TestVenues:
    def test_profiles_registry(self):
        assert (
            PROFILES[Venue.CAPITAL_CFD] is CAPITAL_CFD
            and PROFILES[Venue.ALPACA_SHARES] is ALPACA_SHARES
        )
        assert ALPACA_SHARES.financing_annual == 0.0 and CAPITAL_CFD.financing_annual > 0
        assert ALPACA_SHARES.spread_pct < CAPITAL_CFD.spread_pct

    def test_to_cost_config_overrides_only_venue_fields(self, config):
        out = ALPACA_SHARES.to_cost_config(config.cost)
        assert out.default_spread_pct == ALPACA_SHARES.spread_pct
        assert out.overnight_financing_annual == 0.0 and out.borrow_fee_annual == 0.03
        assert out.slippage_model == config.cost.slippage_model
        assert out.min_edge_to_cost_ratio == config.cost.min_edge_to_cost_ratio

    def test_comparison_math(self):
        cmp_ = VenueComparison(ALPACA_SHARES, gross_edge=0.03, cost=0.01, required_ratio=3.0)
        assert (
            cmp_.ratio == pytest.approx(3.0)
            and cmp_.passes
            and cmp_.net_edge == pytest.approx(0.02)
        )
        assert "GECTI" in cmp_.render()
        zero = VenueComparison(ALPACA_SHARES, 0.03, 0.0, 3.0)
        assert zero.ratio == 0.0 and not zero.passes and "KALDI" in zero.render()

    def test_compare_venues_alpaca_cheaper_than_cfd_for_holding(self, config):
        c = {v.profile.venue: v for v in compare_venues(0.01, config.cost, holding_days=5)}
        assert c[Venue.ALPACA_SHARES].cost < c[Venue.CAPITAL_CFD].cost
        assert c[Venue.CAPITAL_CFD].required_ratio == config.cost.min_edge_to_cost_ratio

    def test_short_leg_adds_cost(self, config):
        base = compare_venues(0.01, config.cost, holding_days=5)
        both = compare_venues(0.01, config.cost, holding_days=5, include_short_leg=True)
        for a, b in zip(base, both, strict=True):
            assert b.cost > a.cost and b.is_short_leg and not a.is_short_leg

    def test_render_comparison_flags_all_failing(self, config):
        comps = compare_venues(0.0001, config.cost, holding_days=5)
        text = render_comparison("LBL", comps, 0.0001)
        assert text.startswith("LBL") and "hicbir mekanda kapi gecilmiyor" in text
        ok = compare_venues(0.5, config.cost, holding_days=5)
        assert "hicbir mekanda" not in render_comparison("L", ok, 0.5)
